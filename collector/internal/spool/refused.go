package spool

import (
	"crypto/sha256"
	"errors"
	"fmt"
	"path/filepath"
)

// ErrEventRefused marks an event the destination will never take as it is, for example one
// over the server's or the stream's size limit. Sending it again gives the same answer, so
// a drain sets it aside (SetAsideEvent) instead of stopping at it on every restart. An
// error that may pass (unreachable, full, not authorised) must not be marked with it.
var ErrEventRefused = errors.New("spool: event refused by the destination")

// SetAsideEvent keeps one refused event in the spool directory and returns the file's path.
// The caller then acknowledges the event, so the ones behind it are sent.
//
// The file is a segment of its own, durable before this returns, under a name that ends in
// unreadableSuffix: nothing sends or deletes it, SetAsideSegments counts it, and it counts
// toward the size bound. The name comes from the content, so an event set aside again after
// a crash before the acknowledgement does not become two files.
func (s *Spool) SetAsideEvent(eventJSON []byte) (string, error) {
	s.mu.Lock()
	defer s.mu.Unlock()

	sw, err := newSegmentWriter(s.dir, s.seqNum)
	if err != nil {
		return "", fmt.Errorf("spool: set aside a refused event: %w", err)
	}
	digest := sha256.Sum256(eventJSON)
	sw.dstPath = filepath.Join(s.dir, fmt.Sprintf("refused-%x%s", digest[:16], unreadableSuffix))
	if err := sw.writeEvent(eventJSON); err != nil {
		sw.abort()
		return "", fmt.Errorf("spool: set aside a refused event: %w", err)
	}
	if err := sw.commit(); err != nil {
		sw.abort()
		return "", fmt.Errorf("spool: set aside a refused event: %w", err)
	}
	if s.metrics != nil {
		s.metrics.IncDroppedSegments() // not forwarded: counted like a segment set aside
	}
	return sw.dstPath, nil
}
