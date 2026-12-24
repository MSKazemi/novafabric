package novaseal

import (
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/tls"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/url"
	"sync"
	"time"
)

// kmsKeyResponse is the JSON shape returned by the KMS active-key endpoint.
type kmsKeyResponse struct {
	KeyID      string `json:"key_id"`
	PrivateKey []byte `json:"private_key"` // raw 64-byte Ed25519 key
}

// KeystoreConfig holds the configuration for a production [Keystore] backed
// by an mTLS KMS endpoint.
type KeystoreConfig struct {
	// Endpoint is the base URL of the NovaSeal KMS, e.g.
	// "https://kms.internal:8443". Required. http:// is refused unless the host
	// is a loopback address, because the KMS answers with the private key.
	Endpoint string

	// CacheTTL is how long a fetched key is considered fresh before the
	// Keystore re-fetches from the KMS. Defaults to 5 minutes.
	CacheTTL time.Duration

	// RotationInterval is how often the background rotation goroutine wakes
	// up to check for a new active key. Defaults to 1 hour.
	RotationInterval time.Duration

	// FailOpen controls behaviour when the KMS is unreachable. When false
	// (the default), GetActiveSigner returns an error if the cache is stale
	// and the KMS cannot be reached. When true, the most recent cached key
	// is returned instead.
	FailOpen bool
}

// withDefaults returns a copy of cfg with zero-value durations replaced by
// the documented defaults.
func (cfg KeystoreConfig) withDefaults() KeystoreConfig {
	if cfg.CacheTTL == 0 {
		cfg.CacheTTL = 5 * time.Minute
	}
	if cfg.RotationInterval == 0 {
		cfg.RotationInterval = time.Hour
	}
	return cfg
}

// Keystore fetches and caches signing keys from a remote KMS over mTLS.
// It maintains the current active key and the previous key (for a 30-second
// overlap window after rotation). Keystore is safe for concurrent use.
type Keystore struct {
	cfg    KeystoreConfig
	client *http.Client

	mu        sync.RWMutex
	active    *Ed25519Signer
	previous  *Ed25519Signer
	fetchedAt time.Time
	rotatedAt time.Time

	stopCh    chan struct{}
	closeOnce sync.Once
	wg        sync.WaitGroup
}

// NewKeystore creates a Keystore that authenticates to the KMS using the
// supplied TLS client certificate. It starts a background goroutine that
// rotates the key on [KeystoreConfig.RotationInterval].
//
// Returns an error if the initial key fetch from the KMS fails.
func NewKeystore(cfg KeystoreConfig, tlsCert tls.Certificate) (*Keystore, error) {
	cfg = cfg.withDefaults()
	if cfg.Endpoint == "" {
		return nil, fmt.Errorf("novaseal: KeystoreConfig.Endpoint must not be empty")
	}
	if err := checkEndpoint(cfg.Endpoint); err != nil {
		return nil, err
	}
	// withDefaults replaces only zero. A negative RotationInterval reached
	// time.NewTicker in the rotation goroutine, which panics on a non-positive
	// duration and took the whole process down after the initial fetch had
	// already succeeded; a negative CacheTTL made every call a KMS round trip.
	if cfg.CacheTTL < 0 {
		return nil, fmt.Errorf("novaseal: KeystoreConfig.CacheTTL must not be negative, got %s", cfg.CacheTTL)
	}
	if cfg.RotationInterval < 0 {
		return nil, fmt.Errorf("novaseal: KeystoreConfig.RotationInterval must not be negative, got %s", cfg.RotationInterval)
	}

	transport := &http.Transport{
		TLSClientConfig: &tls.Config{
			Certificates: []tls.Certificate{tlsCert},
			MinVersion:   tls.VersionTLS13,
		},
	}

	ks := &Keystore{
		cfg: cfg,
		client: &http.Client{
			Transport: transport,
			Timeout:   10 * time.Second,
			CheckRedirect: func(req *http.Request, via []*http.Request) error {
				if len(via) >= 10 { // net/http's own limit, which this function replaces
					return errors.New("novaseal: KMS stopped after 10 redirects")
				}
				return checkEndpointURL(req.URL)
			},
		},
		stopCh: make(chan struct{}),
	}

	// Perform an initial fetch so the keystore is usable immediately.
	initCtx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	if err := ks.fetchActive(initCtx); err != nil {
		return nil, fmt.Errorf("novaseal: initial key fetch failed: %w", err)
	}

	ks.wg.Add(1)
	go ks.rotationLoop()

	return ks, nil
}

// ErrInsecureEndpoint reports a KMS URL that would send the private signing key
// over the network without TLS.
var ErrInsecureEndpoint = errors.New("novaseal: the KMS endpoint must be an https:// URL (http:// only on a loopback address)")

// checkEndpoint refuses a KMS endpoint that is not https. Its errors do not
// repeat the endpoint, which may hold a credential.
func checkEndpoint(endpoint string) error {
	u, err := url.Parse(endpoint)
	if err != nil {
		return ErrInsecureEndpoint
	}
	return checkEndpointURL(u)
}

// checkEndpointURL is checkEndpoint for a parsed URL; redirects go through it too.
func checkEndpointURL(u *url.URL) error {
	if u.Scheme == "https" {
		return nil
	}
	if u.Scheme == "http" {
		if ip := net.ParseIP(u.Hostname()); u.Hostname() == "localhost" || (ip != nil && ip.IsLoopback()) {
			return nil
		}
	}
	return ErrInsecureEndpoint
}

// GetActiveSigner returns a [Signer] for the current active key.
//
// If the cached key is fresher than [KeystoreConfig.CacheTTL], it is returned
// without a network call. When the cache is stale and the KMS is unreachable:
//   - FailOpen == false (default): returns an error.
//   - FailOpen == true: returns the most recently cached key, if any.
func (ks *Keystore) GetActiveSigner(ctx context.Context) (Signer, error) {
	ks.mu.RLock()
	active := ks.active
	fetchedAt := ks.fetchedAt
	ks.mu.RUnlock()

	if active != nil && time.Since(fetchedAt) < ks.cfg.CacheTTL {
		return active, nil
	}

	// Cache is stale — attempt a fresh fetch.
	if err := ks.fetchActive(ctx); err != nil {
		ks.mu.RLock()
		cached := ks.active
		ks.mu.RUnlock()

		if ks.cfg.FailOpen && cached != nil {
			slog.Warn("novaseal: KMS unreachable, using cached key (FailOpen=true)",
				"error", err)
			return cached, nil
		}
		return nil, fmt.Errorf("novaseal: failed to fetch active key: %w", err)
	}

	ks.mu.RLock()
	defer ks.mu.RUnlock()
	return ks.active, nil
}

// RotateKey fetches a new active key from the KMS immediately, promoting the
// current active key to previous for the 30-second overlap window.
func (ks *Keystore) RotateKey(ctx context.Context) error {
	return ks.rotate(ctx)
}

// Close stops the background rotation goroutine and waits for it to exit.
// It is safe to call more than once.
func (ks *Keystore) Close() {
	ks.closeOnce.Do(func() { close(ks.stopCh) })
	ks.wg.Wait()
}

// PreviousSigner returns the signer for the key that was active before the
// most recent rotation, or nil if no rotation has occurred or the 30-second
// overlap window has expired.
func (ks *Keystore) PreviousSigner() Signer {
	const overlapWindow = 30 * time.Second

	ks.mu.RLock()
	defer ks.mu.RUnlock()

	if ks.previous == nil {
		return nil
	}
	if time.Since(ks.rotatedAt) > overlapWindow {
		return nil
	}
	return ks.previous
}

// fetchActive retrieves the current active key from the KMS and updates the
// cache, keeping a replaced key as previous. Caller must not hold ks.mu.
func (ks *Keystore) fetchActive(ctx context.Context) error {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, ks.cfg.Endpoint+"/v1/keys/active", nil)
	if err != nil {
		return err
	}
	req.Header.Set("Accept", "application/json")

	resp, err := ks.client.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()

	if resp.StatusCode != http.StatusOK {
		body, _ := io.ReadAll(io.LimitReader(resp.Body, 1024))
		return fmt.Errorf("KMS returned HTTP %d: %s", resp.StatusCode, body)
	}

	var kmsResp kmsKeyResponse
	if err := json.NewDecoder(resp.Body).Decode(&kmsResp); err != nil {
		return fmt.Errorf("decode KMS response: %w", err)
	}

	signer, err := NewEd25519Signer(kmsResp.KeyID, ed25519.PrivateKey(kmsResp.PrivateKey))
	if err != nil {
		return fmt.Errorf("construct signer from KMS key: %w", err)
	}

	ks.mu.Lock()
	// A refresh usually sees a new key before the rotation timer does. The old key
	// is kept in the same critical section, so no concurrent fetch can lose it.
	if old := ks.active; old != nil && (old.keyID != signer.keyID || !old.publicKey.Equal(signer.publicKey)) {
		ks.previous = old
		ks.rotatedAt = time.Now()
	}
	ks.active = signer
	ks.fetchedAt = time.Now()
	ks.mu.Unlock()

	slog.Info("novaseal: active signing key refreshed", "key_id", kmsResp.KeyID)
	return nil
}

// rotate fetches the active key now. fetchActive moves a replaced key to previous
// with a 30-second expiry.
func (ks *Keystore) rotate(ctx context.Context) error {
	ks.mu.RLock()
	oldActive := ks.active
	ks.mu.RUnlock()

	if err := ks.fetchActive(ctx); err != nil {
		return err
	}

	ks.mu.Lock()
	rotatedAt := time.Now()
	// With no replaced key on record, previous is the key that was active. A
	// recorded one stays: the KMS may have answered with an unchanged key.
	if ks.previous == nil {
		ks.previous = oldActive
		ks.rotatedAt = rotatedAt
	}
	ks.mu.Unlock()

	// Log the local copy: reading ks.rotatedAt after Unlock raced with a
	// concurrent RotateKey or the background rotation writing it.
	slog.Info("novaseal: key rotation complete", "rotated_at", rotatedAt)
	return nil
}

// rotationLoop is the background goroutine that rotates the key periodically.
func (ks *Keystore) rotationLoop() {
	defer ks.wg.Done()
	ticker := time.NewTicker(ks.cfg.RotationInterval)
	defer ticker.Stop()

	for {
		select {
		case <-ks.stopCh:
			return
		case <-ticker.C:
			rotCtx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
			if err := ks.rotate(rotCtx); err != nil {
				slog.Error("novaseal: background key rotation failed", "error", err)
			}
			cancel()
		}
	}
}

// GenerateEd25519KeyPair generates a new Ed25519 keypair using a
// cryptographically secure random source. It is exported for use by
// [LocalWALKeystore] and testing helpers.
func GenerateEd25519KeyPair() (ed25519.PublicKey, ed25519.PrivateKey, error) {
	pub, priv, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		return nil, nil, fmt.Errorf("novaseal: ed25519 key generation: %w", err)
	}
	return pub, priv, nil
}
