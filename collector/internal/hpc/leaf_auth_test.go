package hpc

import (
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/pem"
	"math/big"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/nats-io/nats-server/v2/server"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// writeLeafCerts writes leaf.crt, leaf.key, ca.crt, local.crt and local.key (one
// self-signed pair is enough for the config loader) to dir.
func writeLeafCerts(t *testing.T, dir string) {
	t.Helper()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	require.NoError(t, err)
	tmpl := &x509.Certificate{
		SerialNumber: big.NewInt(1),
		Subject:      pkix.Name{CommonName: "nova-leaf"},
		NotBefore:    time.Now().Add(-time.Minute),
		NotAfter:     time.Now().Add(time.Hour),
	}
	der, err := x509.CreateCertificate(rand.Reader, tmpl, tmpl, &key.PublicKey, key)
	require.NoError(t, err)
	keyDER, err := x509.MarshalPKCS8PrivateKey(key)
	require.NoError(t, err)
	certPEM := pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der})
	keyPEM := pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: keyDER})
	for name, data := range map[string][]byte{"leaf.crt": certPEM, "ca.crt": certPEM, "leaf.key": keyPEM,
		"local.crt": certPEM, "local.key": keyPEM} {
		require.NoError(t, os.WriteFile(filepath.Join(dir, name), data, 0o600))
	}
}

func leafConfigPath(t *testing.T, tlsDir string) string {
	t.Helper()
	dir := t.TempDir()
	leaf := NewLeaf(LeafConfig{SpoolDir: dir, NodeID: "n0", HubAddress: "tls://hub.example:7422", TLSDir: tlsDir})
	cfgPath := filepath.Join(dir, "nats-leaf.conf")
	require.NoError(t, leaf.writeNATSConfig(cfgPath))
	return cfgPath
}

// TestLeaf_NATSConfigIsLoopbackAndPresentsACertificate loads the generated leaf
// config with nats-server's own config loader: local clients are served on
// loopback only, and the connection to the hub carries a client certificate.
func TestLeaf_NATSConfigIsLoopbackAndPresentsACertificate(t *testing.T) {
	certs := t.TempDir()
	writeLeafCerts(t, certs)

	opts, err := server.ProcessConfigFile(leafConfigPath(t, certs))
	require.NoError(t, err)
	assert.Equal(t, "127.0.0.1", opts.Host)
	assert.Equal(t, 4222, opts.Port)
	require.Len(t, opts.LeafNode.Remotes, 1)
	remote := opts.LeafNode.Remotes[0]
	assert.Empty(t, remote.LocalAccount)
	require.NotNil(t, remote.TLSConfig)
	assert.Len(t, remote.TLSConfig.Certificates, 1)
	assert.False(t, remote.TLSConfig.InsecureSkipVerify)
}

// TestLeaf_NATSConfigNeedsTheCertificate: without the files the config does not
// load, so no leaf starts without a credential.
func TestLeaf_NATSConfigNeedsTheCertificate(t *testing.T) {
	_, err := server.ProcessConfigFile(leafConfigPath(t, t.TempDir()))
	assert.Error(t, err)
}

// TestLeaf_TLSDirDefault pins the location deploy/hpc documents.
func TestLeaf_TLSDirDefault(t *testing.T) {
	assert.Equal(t, "/etc/nats/tls", NewLeaf(LeafConfig{SpoolDir: t.TempDir()}).cfg.TLSDir)
}

// The hub address comes from prolog.sh and the Ansible inventory as host:port.
// nats-server's own loader must read back the host and port the operator gave.
func TestLeaf_HubAddressForms(t *testing.T) {
	certs := t.TempDir()
	writeLeafCerts(t, certs)
	render := func(address string) (string, error) {
		dir := t.TempDir()
		leaf := NewLeaf(LeafConfig{SpoolDir: dir, NodeID: "n0", HubAddress: address, TLSDir: certs})
		path := filepath.Join(dir, "nats-leaf.conf")
		return path, leaf.writeNATSConfig(path)
	}
	for address, want := range map[string]string{
		"hub.example:7422":       "tls://hub.example:7422",
		"10.0.0.1:7422":          "tls://10.0.0.1:7422",
		"[fd00::1]:7422":         "tls://[fd00::1]:7422",
		"tls://hub.example:7422": "tls://hub.example:7422",
		"nats://127.0.0.1:14222": "nats://127.0.0.1:14222",
	} {
		path, err := render(address)
		require.NoError(t, err, address)
		opts, err := server.ProcessConfigFile(path)
		require.NoError(t, err, address)
		require.Len(t, opts.LeafNode.Remotes, 1)
		require.Len(t, opts.LeafNode.Remotes[0].URLs, 1)
		assert.Equal(t, want, opts.LeafNode.Remotes[0].URLs[0].String(), address)
		assert.False(t, opts.JetStream, "a leaf with a store could acknowledge what the hub never saw")
	}
	for _, address := range []string{
		"", "hub.example", ":7422", "http://hub:7422", "tls://u:p@hub:7422", "hub:7422/x", `hub":7422`,
	} {
		_, err := render(address)
		assert.ErrorIs(t, err, ErrInvalidHubAddress, address)
		if address != "" {
			assert.NotContains(t, err.Error(), address)
		}
	}
}
