package main

import (
	"errors"
	"os"
	"testing"

	"github.com/MSKazemi/novafabric/collector/internal/spool"
)

func TestWriteSegmentRefusesAnEmbeddedNewline(t *testing.T) {
	dir := t.TempDir()
	err := writeSegment(dir, []byte("{\"a\":\n1}"))
	if !errors.Is(err, spool.ErrEmbeddedNewline) {
		t.Fatalf("want ErrEmbeddedNewline, got %v", err)
	}
	entries, err := os.ReadDir(dir)
	if err != nil {
		t.Fatal(err)
	}
	if len(entries) != 0 {
		t.Fatalf("a refused event left %d file(s)", len(entries))
	}
	if err := writeSegment(dir, []byte("{}\n")); err != nil {
		t.Fatalf("one trailing newline must be accepted: %v", err)
	}
}
