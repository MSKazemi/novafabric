package hpc

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/nats-io/nats-server/v2/server"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

const testLeafPassword = "nf0123456789abcdef0123456789abcdef"

// TestMain gives the package's other tests the password a leaf needs to start.
func TestMain(m *testing.M) {
	if err := os.Setenv(LeafPasswordEnv, testLeafPassword); err != nil {
		panic(err)
	}
	os.Exit(m.Run())
}

// Every user of a node can reach its loopback, so the leaf's local listener asks
// for a password and serves TLS, which is how the forwarder knows the leaf.
func TestLeaf_LocalListenerRequiresTLSAndAPassword(t *testing.T) {
	t.Setenv(LeafPasswordEnv, testLeafPassword)
	certs := t.TempDir()
	writeLeafCerts(t, certs)
	path := leafConfigPath(t, certs)

	opts, err := server.ProcessConfigFile(path)
	require.NoError(t, err)
	require.NotNil(t, opts.TLSConfig, "plaintext local listener")
	assert.False(t, opts.AllowNonTLS)
	assert.Empty(t, opts.NoAuthUser)
	require.Len(t, opts.Users, 1)
	assert.Equal(t, "nova-forwarder", opts.Users[0].Username)
	assert.Equal(t, testLeafPassword, opts.Users[0].Password)
}

// The spool directory, where the config is written, may be on a shared file
// system: the config names the variable and does not hold the password.
func TestLeaf_TheConfigDoesNotHoldThePassword(t *testing.T) {
	t.Setenv(LeafPasswordEnv, testLeafPassword)
	certs := t.TempDir()
	writeLeafCerts(t, certs)
	assert.NotContains(t, readFile(t, leafConfigPath(t, certs)), testLeafPassword)
}

// nats-server starts a listener that takes an empty password when the variable
// is set and empty, and reads some values as numbers. The leaf starts neither.
func TestLeaf_RefusesAWeakOrMissingPassword(t *testing.T) {
	for name, password := range map[string]string{
		"empty":        "",
		"short":        "nf0123456789",
		"digit first":  "0123456789abcdef0123456789abcdef",
		"other symbol": "nf0123456789abcdef0123456789abcde\"",
		"space":        "nf0123456789abcdef 123456789abcdef",
	} {
		t.Setenv(LeafPasswordEnv, password)
		dir := t.TempDir()
		leaf := NewLeaf(LeafConfig{SpoolDir: dir, NodeID: "n0", HubAddress: "tls://hub.example:7422"})
		err := leaf.writeNATSConfig(filepath.Join(dir, "nats-leaf.conf"))
		assert.ErrorIs(t, err, ErrLeafPassword, name)
		if len(password) > 8 {
			assert.False(t, strings.Contains(err.Error(), password), name)
		}
	}
}

func readFile(t *testing.T, path string) string {
	t.Helper()
	data, err := os.ReadFile(path)
	require.NoError(t, err)
	return string(data)
}
