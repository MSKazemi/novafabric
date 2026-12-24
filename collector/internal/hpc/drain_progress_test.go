package hpc

import (
	"fmt"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// The job-end drain is killed at a wall-clock limit. The checkpoint was written only at the
// end of a pass, so a pass longer than the limit was sent again by every drain and none ever
// got further.
func TestDrainCommitsProgressWithinAPass(t *testing.T) {
	dir := t.TempDir()
	ss, err := NewSpoolStore(dir, 1<<30, nil)
	require.NoError(t, err)
	for i := 0; i < 4; i++ {
		require.NoError(t, ss.Write([]byte(fmt.Sprintf(`{"i":%d}`, i))))
	}

	var afterKill []string
	n := 0
	require.NoError(t, ss.Drain(1000, func([]byte) error {
		n++
		if n == 2 {
			time.Sleep(1100 * time.Millisecond) // a slow acknowledgement
		}
		if n == 3 { // killed here: what would the next process read?
			next, err := NewSpoolStore(dir, 1<<30, nil)
			require.NoError(t, err)
			batch, err := next.sp.ReadBatch(1000)
			require.NoError(t, err)
			for _, ev := range batch {
				afterKill = append(afterKill, string(ev))
			}
		}
		return nil
	}))

	assert.Equal(t, 4, n)
	assert.Equal(t, []string{`{"i":2}`, `{"i":3}`}, afterKill)
}
