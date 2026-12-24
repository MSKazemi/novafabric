package novaseal_test

import (
	"context"
	"crypto/tls"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"
	"time"

	"github.com/MSKazemi/novafabric/collector/pkg/novaseal"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// rotatingKMS serves an active key that the test replaces with next.
type rotatingKMS struct {
	mu   sync.Mutex
	id   string
	priv []byte
}

func (k *rotatingKMS) next(t *testing.T, id string) {
	t.Helper()
	_, priv, err := novaseal.GenerateEd25519KeyPair()
	require.NoError(t, err)
	k.mu.Lock()
	defer k.mu.Unlock()
	k.id, k.priv = id, priv
}

func (k *rotatingKMS) ServeHTTP(w http.ResponseWriter, _ *http.Request) {
	k.mu.Lock()
	defer k.mu.Unlock()
	_ = json.NewEncoder(w).Encode(map[string]any{"key_id": k.id, "private_key": k.priv})
}

// newRotatingKeystore has a cache that is stale on every call.
func newRotatingKeystore(t *testing.T) (*novaseal.Keystore, *rotatingKMS) {
	t.Helper()
	kms := &rotatingKMS{}
	kms.next(t, "key-1")
	srv := httptest.NewServer(kms)
	t.Cleanup(srv.Close)
	ks, err := novaseal.NewKeystore(novaseal.KeystoreConfig{Endpoint: srv.URL, CacheTTL: time.Nanosecond}, tls.Certificate{})
	require.NoError(t, err)
	return ks, kms
}

// The cache (5 minutes) expires long before the rotation timer (1 hour), so a
// refresh is where a new key is usually seen first. It dropped the old key, and
// what that key had just signed no longer verified in the overlap window.
func TestKeystore_ACacheRefreshKeepsThePreviousKey(t *testing.T) {
	ks, kms := newRotatingKeystore(t)
	t.Cleanup(ks.Close)
	old, err := ks.GetActiveSigner(context.Background())
	require.NoError(t, err)
	require.Nil(t, ks.PreviousSigner(), "no rotation yet")
	sig, keyID, err := old.Sign(context.Background(), []byte("canonical"))
	require.NoError(t, err)

	kms.next(t, "key-2")
	_, err = ks.GetActiveSigner(context.Background())
	require.NoError(t, err)
	require.NotNil(t, ks.PreviousSigner())
	assert.NoError(t, ks.PreviousSigner().Verify(context.Background(), []byte("canonical"), sig, keyID))

	// The rotation timer then finds the same key: the old one must stay.
	require.NoError(t, ks.RotateKey(context.Background()))
	assert.NoError(t, ks.PreviousSigner().Verify(context.Background(), []byte("canonical"), sig, keyID))
}

// A deferred Close after an explicit one closed a closed channel.
func TestKeystore_CloseTwiceIsSafe(t *testing.T) {
	ks, _ := newRotatingKeystore(t)
	ks.Close()
	assert.NotPanics(t, ks.Close)

	ks, _ = newRotatingKeystore(t)
	var wg sync.WaitGroup
	for i := 0; i < 4; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			ks.Close()
		}()
	}
	wg.Wait()
}
