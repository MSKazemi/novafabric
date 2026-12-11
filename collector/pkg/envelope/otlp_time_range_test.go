package envelope_test

import (
	"math"
	"testing"
	"time"

	otlplogspb "go.opentelemetry.io/proto/otlp/logs/v1"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/MSKazemi/novafabric/collector/pkg/envelope"
)

// ToOTLPLogRecord cast StartedAt.UnixNano() to uint64. For the zero time UnixNano is
// undefined (it wraps), and the record carried a timestamp in the year 2339; for a time
// before 1970 the negative value wrapped to centuries ahead. OTLP's "unknown" is 0.
func TestToOTLPLogRecord_ZeroStartedAtIsUnknown(t *testing.T) {
	e := envelope.New("RunStarted", "a", "r", "g")
	e.StartedAt = time.Time{}

	lr := envelope.ToOTLPLogRecord(e)

	assert.Equal(t, uint64(0), lr.TimeUnixNano)
}

func TestToOTLPLogRecord_OutOfRangeStartedAtIsUnknown(t *testing.T) {
	for name, ts := range map[string]time.Time{
		"one second before the epoch": time.Unix(-1, 0).UTC(),
		"1900":                        time.Date(1900, 1, 1, 0, 0, 0, 0, time.UTC),
		"after 2262":                  time.Date(2300, 1, 1, 0, 0, 0, 0, time.UTC),
	} {
		t.Run(name, func(t *testing.T) {
			e := envelope.New("RunStarted", "a", "r", "g")
			e.StartedAt = ts

			lr := envelope.ToOTLPLogRecord(e)

			assert.Equal(t, uint64(0), lr.TimeUnixNano, "StartedAt %s", ts)
		})
	}
}

func TestToOTLPLogRecord_InRangeStartedAtIsKept(t *testing.T) {
	for _, ts := range []time.Time{
		time.Date(2026, 5, 12, 10, 0, 0, 123, time.UTC),
		time.Unix(0, 1).UTC(),
		time.Unix(0, math.MaxInt64).UTC(),
	} {
		e := envelope.New("RunStarted", "a", "r", "g")
		e.StartedAt = ts

		lr := envelope.ToOTLPLogRecord(e)

		assert.Equal(t, uint64(ts.UnixNano()), lr.TimeUnixNano, "StartedAt %s", ts)
	}
}

func TestOTLPRoundTrip_ZeroStartedAtStaysZero(t *testing.T) {
	e := envelope.New("RunStarted", "a", "r", "g")
	e.StartedAt = time.Time{}

	recovered, err := envelope.FromOTLPLogRecord(envelope.ToOTLPLogRecord(e))

	require.NoError(t, err)
	assert.True(t, recovered.StartedAt.IsZero(),
		"a zero start time must come back zero, not as %s", recovered.StartedAt)
}

// A TimeUnixNano above math.MaxInt64 was converted with int64(), wrapped negative and came
// back as a date before 1970.
func TestFromOTLPLogRecord_TimeAboveInt64IsUnknown(t *testing.T) {
	lr := envelope.ToOTLPLogRecord(envelope.New("RunStarted", "a", "r", "g"))
	for _, ns := range []uint64{uint64(math.MaxInt64) + 1, math.MaxUint64} {
		lr.TimeUnixNano = ns

		e, err := envelope.FromOTLPLogRecord(lr)

		require.NoError(t, err)
		assert.True(t, e.StartedAt.IsZero(), "TimeUnixNano %d must read as unknown, got %s", ns, e.StartedAt)
	}
}

func TestFromOTLPLogRecord_MaxInt64TimeIsKept(t *testing.T) {
	lr := &otlplogspb.LogRecord{TimeUnixNano: math.MaxInt64}
	lr.Attributes = envelope.ToOTLPLogRecord(envelope.New("RunStarted", "a", "r", "g")).Attributes

	e, err := envelope.FromOTLPLogRecord(lr)

	require.NoError(t, err)
	assert.Equal(t, time.Unix(0, math.MaxInt64).UTC(), e.StartedAt)
}
