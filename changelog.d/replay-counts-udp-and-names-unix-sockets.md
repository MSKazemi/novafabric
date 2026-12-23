---
section: Changed
---

- **`nova replay` now counts a UDP datagram and a direct `_socket` connect, and names a Unix-socket connection as a coverage gap (experimental).** The network observer used to see only `socket.socket.connect` / `connect_ex`. An IPv4/IPv6 datagram sent with `sendto` / `sendmsg` (once per socket and destination) and a connect on a `_socket.socket` used directly now count in `network_connections_live`, so a model request sent that way no longer reads as zero live calls; past loopback it is an `unserved_network` divergence in a strict replay. An AF_UNIX connection is not an IP destination: it is named `unix_socket` in `replay_contract.network_observation_gaps`, the coverage reads `partial`, and `--require-faithful` exits 4. DNS lookups and native-code transports other than the named ones are still not seen. [Replay modes](docs/architecture/replay-modes.md).
