// Package novasealbatchsigner exposes the novaseal_batch_signer processor
// factory to code outside the collector module.
//
// The processor lives in internal/processor/novasealbatchsigner, and Go does not
// let another module import an internal package. The OpenTelemetry Collector
// Builder (collector/ocb/builder-config.yaml) generates a separate module, so it
// imports this package instead. The factory is the same one
// cmd/novafabric-collector registers.
//
// Maturity: experimental (OTel stability Alpha).
package novasealbatchsigner

import (
	"go.opentelemetry.io/collector/processor"

	internal "github.com/MSKazemi/novafabric/collector/internal/processor/novasealbatchsigner"
)

// NewFactory returns the processor.Factory for the novaseal_batch_signer
// processor.
func NewFactory() processor.Factory {
	return internal.NewFactory()
}
