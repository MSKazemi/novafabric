package novaseal_test

import (
	"context"
	"crypto/tls"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"
	"time"

	"github.com/MSKazemi/novafabric/collector/pkg/novaseal"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// kmsStub serves /v1/keys/active over plain HTTP (the keystore's transport
// carries a TLS config, which a plain http:// URL ignores) and counts requests.
func kmsStub(t *testing.T) (*httptest.Server, *atomic.Int64) {
	t.Helper()
	_, priv, err := novaseal.GenerateEd25519KeyPair()
	require.NoError(t, err)
	var hits atomic.Int64
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		hits.Add(1)
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{"key_id": "kms-key-1", "private_key": []byte(priv)})
	}))
	t.Cleanup(srv.Close)
	return srv, &hits
}

// A negative RotationInterval used to pass NewKeystore (withDefaults replaces
// only zero) and then panic in time.NewTicker inside the rotation goroutine,
// crashing the process. It is now refused before the KMS is contacted.
func TestNewKeystore_RefusesNegativeRotationInterval(t *testing.T) {
	srv, hits := kmsStub(t)
	var (
		ks  *novaseal.Keystore
		err error
	)
	require.NotPanics(t, func() {
		ks, err = novaseal.NewKeystore(novaseal.KeystoreConfig{
			Endpoint:         srv.URL,
			RotationInterval: -time.Minute,
		}, tls.Certificate{})
	})
	require.Error(t, err)
	assert.Nil(t, ks)
	assert.Contains(t, err.Error(), "RotationInterval must not be negative")
	assert.Zero(t, hits.Load(), "the KMS must not be contacted for an invalid config")
}

func TestNewKeystore_RefusesNegativeCacheTTL(t *testing.T) {
	srv, hits := kmsStub(t)
	ks, err := novaseal.NewKeystore(novaseal.KeystoreConfig{
		Endpoint: srv.URL,
		CacheTTL: -time.Second,
	}, tls.Certificate{})
	require.Error(t, err)
	assert.Nil(t, ks)
	assert.Contains(t, err.Error(), "CacheTTL must not be negative")
	assert.Zero(t, hits.Load())
}

// Zero still means "use the default", and a valid keystore serves its key.
func TestNewKeystore_ZeroDurationsUseDefaults(t *testing.T) {
	srv, hits := kmsStub(t)
	ks, err := novaseal.NewKeystore(novaseal.KeystoreConfig{Endpoint: srv.URL}, tls.Certificate{})
	require.NoError(t, err)
	t.Cleanup(ks.Close)
	assert.Equal(t, int64(1), hits.Load()) // the initial fetch

	signer, err := ks.GetActiveSigner(context.Background())
	require.NoError(t, err)
	sig, keyID, err := signer.Sign(context.Background(), []byte("canonical"))
	require.NoError(t, err)
	assert.Equal(t, "kms-key-1", keyID)
	require.NoError(t, signer.Verify(context.Background(), []byte("canonical"), sig, keyID))
	assert.Equal(t, int64(1), hits.Load(), "a fresh cache needs no second fetch (default CacheTTL 5m)")
}

// RotateKey from several goroutines at once: run under -race, the post-unlock
// read of rotatedAt in the log line was a data race.
func TestKeystore_ConcurrentRotateKey(t *testing.T) {
	srv, _ := kmsStub(t)
	ks, err := novaseal.NewKeystore(novaseal.KeystoreConfig{Endpoint: srv.URL}, tls.Certificate{})
	require.NoError(t, err)
	t.Cleanup(ks.Close)

	done := make(chan error, 4)
	for i := 0; i < 4; i++ {
		go func() { done <- ks.RotateKey(context.Background()) }()
	}
	for i := 0; i < 4; i++ {
		require.NoError(t, <-done)
	}
	assert.NotNil(t, ks.PreviousSigner())
}
