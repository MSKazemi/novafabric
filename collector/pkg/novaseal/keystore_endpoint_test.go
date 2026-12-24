package novaseal_test

import (
	"crypto/tls"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/MSKazemi/novafabric/collector/pkg/novaseal"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// offLoopback is the URL of a local stub under an address that is not a loopback
// address but reaches it on Linux.
func offLoopback(url string) string {
	return strings.Replace(url, "127.0.0.1", "0.0.0.0", 1)
}

// The KMS answers with the private signing key. An http:// endpoint got it in
// plaintext, with no client certificate and no error.
func TestNewKeystore_RefusesAPlaintextEndpoint(t *testing.T) {
	srv, hits := kmsStub(t)
	ks, err := novaseal.NewKeystore(novaseal.KeystoreConfig{Endpoint: offLoopback(srv.URL)}, tls.Certificate{})
	if ks != nil {
		t.Cleanup(ks.Close)
	}
	require.ErrorContains(t, err, "must be an https:// URL")
	assert.Zero(t, hits.Load(), "the key must not be requested")
}

func TestNewKeystore_RefusesARedirectToPlaintext(t *testing.T) {
	srv, hits := kmsStub(t)
	front := httptest.NewServer(http.RedirectHandler(offLoopback(srv.URL)+"/v1/keys/active", http.StatusFound))
	t.Cleanup(front.Close)
	ks, err := novaseal.NewKeystore(novaseal.KeystoreConfig{Endpoint: front.URL}, tls.Certificate{})
	if ks != nil {
		t.Cleanup(ks.Close)
	}
	require.ErrorContains(t, err, "must be an https:// URL")
	assert.Zero(t, hits.Load(), "the key must not be requested")
}

func TestNewKeystore_EndpointErrorHoldsNoCredential(t *testing.T) {
	password := "hunt" + "er2"
	_, err := novaseal.NewKeystore(novaseal.KeystoreConfig{
		Endpoint: "http://user:" + password + "@kms.example:8443"}, tls.Certificate{})
	require.Error(t, err)
	assert.NotContains(t, err.Error(), password)
}
