# Builds novafabric-spool-forwarder for epilog-drain.sh (the SLURM test bed's job-end
# drain proof). Build context: collector/. A test fixture, NOT a release image.
FROM golang:1.27-bookworm@sha256:d545147393d9f53226bb60624f0f53a6173493c9d3eb456ec800e15b9152036e AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 go build -trimpath -o /novafabric-spool-forwarder ./cmd/novafabric-spool-forwarder

FROM scratch
COPY --from=build /novafabric-spool-forwarder /
