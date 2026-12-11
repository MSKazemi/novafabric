//go:build cgo

package main

import (
	"sync"
	"testing"
)

// cffi releases the GIL, so Python threads call into the library at the same time.
// A nil spool_dir is the empty path, which fails and records an error.
func TestConcurrentFailingWritesDoNotRaceOnTheLastError(t *testing.T) {
	var wg sync.WaitGroup
	for i := 0; i < 8; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if rc := SpoolWrite(nil, nil, 0); rc != -1 {
				t.Errorf("want -1 for an empty spool dir, got %d", rc)
			}
			_ = SpoolLastError() // the C copy is not freed: test files cannot call C
		}()
	}
	wg.Wait()
}
