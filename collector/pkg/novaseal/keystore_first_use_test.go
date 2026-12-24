package novaseal_test

import (
	"context"
	"path/filepath"
	"sync"
	"testing"

	"github.com/MSKazemi/novafabric/collector/pkg/novaseal"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// Processes that start together on an empty directory each generated a key under
// a name of its own. They signed with different keys, and every later start
// failed with "multiple dev key PEM files found".
func TestLocalWALKeystore_ConcurrentFirstUseMakesOneKey(t *testing.T) {
	for round := 0; round < 20; round++ {
		dir := t.TempDir()
		const processes = 4
		keyIDs := make([]string, processes)
		errs := make([]error, processes)
		start := make(chan struct{})
		var wg sync.WaitGroup
		for i := 0; i < processes; i++ {
			wg.Add(1)
			go func() {
				defer wg.Done()
				ks := novaseal.NewLocalWALKeystore(novaseal.LocalWALConfig{DevKeysDir: dir})
				<-start
				signer, err := ks.GetActiveSigner(context.Background())
				if err != nil {
					errs[i] = err
					return
				}
				_, keyIDs[i], errs[i] = signer.Sign(context.Background(), []byte("canonical"))
			}()
		}
		close(start)
		wg.Wait()

		for i := range errs {
			require.NoError(t, errs[i])
			assert.Equal(t, keyIDs[0], keyIDs[i], "two processes sign with different keys")
		}
		files, err := filepath.Glob(filepath.Join(dir, "*.pem"))
		require.NoError(t, err)
		require.Len(t, files, 1)
		_, err = novaseal.NewLocalWALKeystore(novaseal.LocalWALConfig{DevKeysDir: dir}).GetActiveSigner(context.Background())
		require.NoError(t, err, "a later start")
	}
}
