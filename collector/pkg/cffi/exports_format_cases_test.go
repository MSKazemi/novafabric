//go:build cgo

package main

import (
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
)

// What a writer decides in the cases shared with the Python writer: the number of the next
// event and the header in front of it.
func TestWriterFollowsTheFormatCases(t *testing.T) {
	raw, err := os.ReadFile("../../internal/spool/testdata/format_cases.json")
	if err != nil {
		t.Fatal(err)
	}
	var doc struct {
		Header struct{ Hex string }
		Cases  []struct {
			Name       string
			Checkpoint *string
			Segments   []struct{ Seq uint64 }
			Others     []string
			Leftovers  []struct{ Name string }
			NextSeq    uint64 `json:"next_seq"`
		}
	}
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatal(err)
	}
	header, err := hex.DecodeString(doc.Header.Hex)
	if err != nil {
		t.Fatal(err)
	}
	for _, c := range doc.Cases {
		t.Run(c.Name, func(t *testing.T) {
			files := map[string]string{}
			for _, name := range c.Others {
				files[name] = ""
			}
			for _, left := range c.Leftovers {
				name := strings.ReplaceAll(left.Name, "{pid}", strconv.Itoa(os.Getpid()))
				files[name] = "a killed writer's event"
			}
			for _, seg := range c.Segments {
				files[fmt.Sprintf("%020d.jsonl", seg.Seq)] = ""
			}
			if c.Checkpoint != nil {
				files["checkpoint.json"] = *c.Checkpoint
			}
			dir := t.TempDir()
			for name, content := range files {
				if err := os.WriteFile(filepath.Join(dir, name), []byte(content), 0o600); err != nil {
					t.Fatal(err)
				}
			}
			spoolSeq = 0 // as in a new process
			if err := writeSegment(dir, []byte(`{"e":9}`)); err != nil {
				t.Fatal(err)
			}
			got, err := os.ReadFile(filepath.Join(dir, fmt.Sprintf("%020d.jsonl", c.NextSeq)))
			if err != nil {
				t.Fatal(err)
			}
			binary.LittleEndian.PutUint32(header[0:4], uint32(os.Getpid()))
			binary.LittleEndian.PutUint64(header[4:12], c.NextSeq)
			if want := string(header) + "{\"e\":9}\n"; string(got) != want {
				t.Fatalf("segment is %q, want %q", got, want)
			}
			for name, content := range files {
				if after, err := os.ReadFile(filepath.Join(dir, name)); err != nil || string(after) != content {
					t.Errorf("the write changed %s: %q, %v", name, after, err)
				}
			}
			if entries, _ := os.ReadDir(dir); len(entries) != len(files)+1 {
				t.Errorf("%d files, want %d: the write left one behind", len(entries), len(files)+1)
			}
		})
	}
}
