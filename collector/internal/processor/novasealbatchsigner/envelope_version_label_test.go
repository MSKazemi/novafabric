package novasealbatchsigner

import (
	"context"
	"fmt"
	"strings"
	"testing"
	"unicode/utf8"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"go.opentelemetry.io/collector/consumer/consumertest"
)

// rejectedVersionSeries returns observed_version label value -> count for the counter.
func rejectedVersionSeries(t *testing.T, reg *prometheus.Registry) map[string]float64 {
	t.Helper()
	families, err := reg.Gather()
	require.NoError(t, err)
	out := map[string]float64{}
	for _, fam := range families {
		if fam.GetName() != "nova_invalid_envelope_version_total" {
			continue
		}
		for _, m := range fam.GetMetric() {
			for _, lp := range m.GetLabel() {
				if lp.GetName() == "observed_version" {
					out[lp.GetValue()] += m.GetCounter().GetValue()
				}
			}
		}
	}
	return out
}

func processorWithRegistry(t *testing.T) (*novaSealBatchSignerProcessor, *prometheus.Registry, *consumertest.LogsSink) {
	t.Helper()
	reg := prometheus.NewRegistry()
	cv := prometheus.NewCounterVec(prometheus.CounterOpts{
		Name: "nova_invalid_envelope_version_total",
		Help: "test",
	}, []string{"observed_version"})
	reg.MustRegister(cv)
	sink := &consumertest.LogsSink{}
	p := buildProcessor(&staticSigner{sig: []byte("sig"), keyID: "k1"}, false, sink)
	p.invalidEnvelopeVersion = cv
	return p, reg, sink
}

// The observed_version label was the raw envelope_version from the record body, which the
// sender controls: every distinct value created a Prometheus series that is never freed.
// 500 records with unique versions must not create 500 series.
func TestRejectedEnvelopeVersionLabelIsBounded(t *testing.T) {
	p, reg, sink := processorWithRegistry(t)

	for i := 0; i < 500; i++ {
		ld := makeEnvelopeLog(fmt.Sprintf("attacker-%d", i))
		require.NoError(t, p.ConsumeLogs(context.Background(), ld))
	}

	series := rejectedVersionSeries(t, reg)
	assert.Equal(t, map[string]float64{"other": 500}, series)
	assert.Equal(t, 0, sink.LogRecordCount(), "every unknown version is still rejected")
}

func TestRejectedNumericEnvelopeVersionKeepsItsLabel(t *testing.T) {
	p, reg, _ := processorWithRegistry(t)

	for _, v := range []string{"2", "99", "2", "999"} {
		require.NoError(t, p.ConsumeLogs(context.Background(), makeEnvelopeLog(v)))
	}

	assert.Equal(t, map[string]float64{"2": 2, "99": 1, "999": 1}, rejectedVersionSeries(t, reg))
}

func TestEnvelopeVersionLabel(t *testing.T) {
	for ver, want := range map[string]string{
		"0":                     "0",
		"2":                     "2",
		"123":                   "123",
		"1000":                  "other",
		"":                      "other",
		"v2":                    "other",
		"2 ":                    "other",
		"2\n":                   "other",
		"-1":                    "other",
		"1.0":                   "other",
		"٣":                     "other", // Arabic-Indic digit three
		strings.Repeat("9", 64): "other",
		`{"nested":"object"}`:   "other",
	} {
		assert.Equal(t, want, envelopeVersionLabel(ver), "version %q", ver)
	}
}

func TestALongRejectedVersionIsCutInTheLog(t *testing.T) {
	assert.Equal(t, "2", envelopeVersionForLog("2"))

	got := envelopeVersionForLog(`{"prompt":"` + strings.Repeat("é", 1000) + `"}`)

	assert.LessOrEqual(t, len(got), maxLoggedVersionBytes+len("...(truncated)"))
	assert.True(t, strings.HasSuffix(got, "...(truncated)"))
	assert.True(t, utf8.ValidString(got))
}
