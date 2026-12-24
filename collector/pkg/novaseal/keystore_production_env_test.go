package novaseal_test

import (
	"context"
	"os"
	"testing"

	"github.com/MSKazemi/novafabric/collector/pkg/novaseal"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// The dev-key keystore refused only the exact string "production": NOVAFABRIC_ENV=prod, Production,
// PRODUCTION, or a value carrying the trailing newline of a templated env file let the dev key
// sign batches in production with nothing but a WARN.
func TestLocalWALKeystore_RefusesProductionInAnyCase(t *testing.T) {
	for _, value := range []string{"Production", "PRODUCTION", " production", "production\n", "\tProDuction ", "prod", "PROD", " Prod\n"} {
		t.Run(value, func(t *testing.T) {
			dir := t.TempDir()
			t.Setenv("NOVAFABRIC_ENV", value)
			ks := novaseal.NewLocalWALKeystore(novaseal.LocalWALConfig{DevKeysDir: dir})

			signer, err := ks.GetActiveSigner(context.Background())

			require.Error(t, err, "NOVAFABRIC_ENV=%q must refuse the dev key", value)
			assert.Nil(t, signer)
			assert.ErrorIs(t, err, novaseal.ErrDevKeyInProduction)
			assert.Contains(t, err.Error(), "NOVAFABRIC_ENV")
			assert.NotContains(t, err.Error(), "\n", "the refusal must be one line")
			entries, readErr := os.ReadDir(dir)
			require.NoError(t, readErr)
			assert.Empty(t, entries, "a refused start must not generate a key file")
		})
	}
}

func TestLocalWALKeystore_NonProductionValuesStillWork(t *testing.T) {
	for _, value := range []string{"", "dev", "staging", "hpc", "preprod", "nonprod", "preproduction", "production-like"} {
		t.Run(value, func(t *testing.T) {
			t.Setenv("NOVAFABRIC_ENV", value)
			ks := novaseal.NewLocalWALKeystore(novaseal.LocalWALConfig{DevKeysDir: t.TempDir()})

			signer, err := ks.GetActiveSigner(context.Background())

			require.NoError(t, err, "NOVAFABRIC_ENV=%q is not production", value)
			assert.NotNil(t, signer)
		})
	}
}

func TestIsProductionEnv(t *testing.T) {
	assert.True(t, novaseal.IsProductionEnv("production"))
	assert.True(t, novaseal.IsProductionEnv("PRODUCTION"))
	assert.True(t, novaseal.IsProductionEnv("  Production\r\n"))
	assert.False(t, novaseal.IsProductionEnv(""))
	assert.True(t, novaseal.IsProductionEnv("prod"))
	assert.True(t, novaseal.IsProductionEnv(" PROD\n"))
	assert.False(t, novaseal.IsProductionEnv("prod2"))
	assert.False(t, novaseal.IsProductionEnv("production2"))
}
