package hpc

import (
	"os"
	"path/filepath"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// The values stand between quotes in the NATS config. A quote in one ended the
// string, and the rest was read as configuration.
func TestLeaf_RefusesAValueThatWouldChangeTheConfig(t *testing.T) {
	t.Setenv(LeafPasswordEnv, "L"+"eaf-node-password-for-tests-0123456789")
	inject := "n0\"\nlisten: \"0.0.0.0:4222\"\nx: \""
	for name, cfg := range map[string]LeafConfig{
		"node ID":           {NodeID: inject},
		"node ID backslash": {NodeID: `n0\`},
		"node ID space":     {NodeID: "n 0"},
		"TLS directory":     {NodeID: "n0", TLSDir: inject},
	} {
		t.Run(name, func(t *testing.T) {
			cfg.SpoolDir, cfg.HubAddress = t.TempDir(), "tls://hub.example:7422"
			path := filepath.Join(cfg.SpoolDir, "nats-leaf.conf")
			require.ErrorIs(t, NewLeaf(cfg).writeNATSConfig(path), errInvalidConfigValue)
			assert.NoFileExists(t, path)
		})
	}

	ok := LeafConfig{SpoolDir: t.TempDir(), NodeID: "gpu-node_01.cluster.example", HubAddress: "tls://hub.example:7422", TLSDir: "/etc/nats tls"}
	path := filepath.Join(ok.SpoolDir, "nats-leaf.conf")
	require.NoError(t, NewLeaf(ok).writeNATSConfig(path))
	written, err := os.ReadFile(path)
	require.NoError(t, err)
	assert.Contains(t, string(written), `server_name: "nova-leaf-gpu-node_01.cluster.example"`)
}
