package forwarder

import (
	"strings"
	"testing"

	"github.com/stretchr/testify/assert"
)

// NATS refuses these subjects, the drain error is fatal, and every restart re-reads the
// same event: one such run_id would stop forwarding for good.
func TestSubjectForNeverBuildsAnUnpublishableSubject(t *testing.T) {
	f := &Forwarder{prefix: "nova.evidence"}
	for _, runID := range []string{"my run", `a\tb`, `a\nb`, ".a", "a.", "a..b"} {
		subject := f.subjectFor([]byte(`{"run_id":"` + strings.ReplaceAll(runID, `"`, `\"`) + `"}`))
		assert.Equal(t, "nova.evidence.unknown", subject, "run_id %q", runID)
	}
	assert.Equal(t, "nova.evidence.run-1_step_2", f.subjectFor([]byte(`{"run_id":"run-1_step_2"}`)))
	// A '.' would split one run across subjects: it goes to unknown as well.
	assert.Equal(t, "nova.evidence.unknown", f.subjectFor([]byte(`{"run_id":"run-1.step_2"}`)))
}
