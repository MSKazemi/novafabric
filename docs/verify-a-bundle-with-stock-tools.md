# Check an Evidence Bundle without NovaFabric

*Status: works today, for a bundle of one run.*

Someone gave you a `bundle.zip`. This page checks it offline with `sha256sum`, OpenSSL 3 and
Python 3's standard library. Nothing from NovaFabric is installed or imported.

It checks the signatures the bundle carries (the signed statements, the custody block, the
capsule's seal and RFC 3161 tokens) and the digests in `manifest.json`, the statements and the
seal. [What it cannot check](#what-it-cannot-check) is listed below, and the scripts print the
parts that apply to your bundle.

**Standard tools alone cannot check a whole bundle.** `sha256sum` and `openssl` check the listed
files and the signatures. They do not see an added file, or an edited manifest whose hash was
recomputed. Those checks need to know the bundle's layout, so step 2 is a short script you can
read. With NovaFabric installed, use `nova verify bundle.zip --public-key signer.pub.pem` for the
bundle and `nova verify checked/files/run-capsule` for the capsule's seal, which also compares
`capsule.yaml` with the sealed manifest.

## 1. Get the signer's key from outside the bundle

The bundle contains the keys that check it, so a forger can put their own there. Ask the signer,
over a channel you trust, for their public key (`~/.novafabric/keys/signing_key.pub.pem` after
`nova init`), and save it as `signer.pub.pem` next to the bundle.

Two more keys are optional, from outside the bundle too: the CA certificate of the machine that
sealed the capsule (`SEAL_CA`) and the CA certificate of the timestamp authority (`TSA_CA`).

## 2. Check the layout and the digests, and unpack

Save this as `check_layout.py`:

```python
"""Check an Evidence Bundle's layout and digests, and unpack it. Exit 0 pass, 1 fail, 2 unknown."""
import base64, hashlib, json, pathlib, re, stat, struct, sys, zipfile

OWN = ("attestations/bundle.intoto.json", "signatures/bundle.sig", "signatures/bundle.cert")
KINDS = {"runcapsule/v0", "redaction-proof/v0", "lineage/v0", "energy-receipts/v0",
         "evidence-bundle-members/v0"}


def stop(code, why):
    print({1: "FAIL", 2: "UNKNOWN"}[code] + ": " + why)
    sys.exit(code)


def need(ok, why):
    if not ok:
        stop(1, why)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def once(pairs):
    need(len(dict(pairs)) == len(pairs), "a JSON key appears twice")
    return dict(pairs)


def load(data):
    return json.loads(data, object_pairs_hook=once)


def pae(kind, body):
    """The bytes a DSSE signature covers."""
    kind = kind.encode()
    return b"DSSEv1 %d %s %d %s" % (len(kind), kind, len(body), body)


def unbase64(text):
    """A seal may use either base64 alphabet, with or without padding."""
    text = text.replace("-", "+").replace("_", "/")
    return base64.b64decode(text + "=" * (-len(text) % 4))


def capsule_root(files):
    level = [hashlib.sha256(b"\x02" + len(n.encode()).to_bytes(4, "big") + n.encode()
                            + hashlib.sha256(files[n]).digest()).digest()
             for n in sorted(files, key=lambda n: n.split("/"))]

    def node(part):
        if len(part) == 1:
            return part[0]
        cut = 1
        while cut * 2 < len(part):
            cut *= 2
        return hashlib.sha256(b"\x01" + node(part[:cut]) + node(part[cut:])).digest()

    return node(level).hex()


def stated_digests(manifest, files, said, statements):
    """The other digests and sizes that the manifest, the statements and the scan carry."""
    for entry in manifest["artifacts"]:
        need(entry["size_bytes"] == len(files[entry["path"]]), "size of " + entry["path"])
    for entry in manifest["attestations"]:
        path, statement = entry["path"], statements[entry["path"]]
        subjects = [s["digest"]["sha256"] for s in statement["subject"]]
        need(entry["sha256"] == "sha256:" + sha(files[path])
             and entry["predicate_type"] == statement["predicateType"]
             and entry["subject_count"] == len(subjects)
             and [h.removeprefix("sha256:") for h in entry["subject_hashes"]] == subjects,
             "attestations[] entry of " + path)
    need({"schemas/" + s["name"]: s["sha256"] for s in manifest["schemas"]}
         == {n: "sha256:" + sha(files[n]) for n in files if n.startswith("schemas/")}, "schemas[]")
    token = files.get("manifest.dsse.tsr")
    need(manifest.get("manifest_dsse_tsr_sha256")
         == (None if token is None else "sha256:" + sha(token)), "manifest_dsse_tsr_sha256")
    for kind, field, name in (
            ("lineage/v0", "lineage_subgraph_hash", "lineage-subgraph/edges.jsonl"),
            ("energy-receipts/v0", "energy_receipts_hash", "run-capsule/energy-receipts.jsonl")):
        if kind in said:
            need(said[kind][1][field].removeprefix("sha256:") == sha(files[name]), field)
    if "run-capsule/redaction-proof.json" in files:
        proof = load(files["run-capsule/redaction-proof.json"])
        # Earlier versions of `nova migrate` rewrote this record and kept the old hash: a note.
        if proof["chain_hash"] != "sha256:" + sha(canonical(
                {k: v for k, v in proof.items() if k != "chain_hash"})):
            print("NOTE: redaction-proof.json does not match its own chain_hash")
        other = [t["ref"] for t in proof.get("targets", []) if t.get("hash_after_redaction")
                 and t["hash_after_redaction"]
                 != "sha256:" + sha(files.get("run-capsule/" + t["ref"], b""))]
        if other:  # capture rewrites capsule.yaml after the scan
            print("NOT CHECKED: the secret scan recorded another digest for", ascii(other))


def capsule_seal(files, out):
    """The seal made at capture: check its digests and write what openssl needs."""
    if "run-capsule/.seal/manifest.dsse" not in files:
        print("NOTE: the capsule carries no seal")
        return
    envelope = load(files["run-capsule/.seal/manifest.dsse"])
    entries = envelope["signatures"]
    if (envelope["payloadType"] != "application/vnd.novafabric.capsule+json"
            or len(entries) != 1 or "cert" not in entries[0] or "pubkey" in entries[0]):
        stop(2, "a form of seal that this script does not know")
    entry, payload = entries[0], unbase64(envelope["payload"])
    sealed, certificate = load(payload), unbase64(entry["cert"])
    need(entry.get("keyid") == sha(certificate), "keyid of the seal")
    intent = sealed.get("_novaseal", {}).get("signing_intent")
    need(intent is None or entry.get("intent", intent) == intent, "intent label of the seal")

    digests = sealed.get("evidence_digests")
    if digests is None:
        print("NOT CHECKED: an older seal that lists no file digests")
    else:
        for name, stated in digests.items():
            data = files.get("run-capsule/" + name)
            need(data is not None and stated["sha256"] == "sha256:" + sha(data)
                 and stated.get("size_bytes", len(data)) == len(data), "sealed file " + ascii(name))
        more = [n[len("run-capsule/"):] for n in files if n.startswith("run-capsule/")
                and not n.startswith("run-capsule/.seal/")
                and n[len("run-capsule/"):] not in (*digests, "capsule.yaml")]
        if more:
            print("NOT CHECKED: files the seal does not cover", ascii(more))
    print("NOT CHECKED: capsule.yaml against the sealed manifest (no YAML reader here)")
    if "run-capsule/.seal/log-entry.json" in files:
        logged = load(files["run-capsule/.seal/log-entry.json"])["entry"]
        need(logged["capsule_id"] == sha(payload) and logged["keyid"] == entry["keyid"],
             "log-entry.json names another seal")
        print("NOT CHECKED: the seal's log proof (nobody signed the log's root)")

    folder, kind = out / "seal", envelope["payloadType"].encode()
    folder.mkdir()
    (folder / "seal.msg").write_bytes(pae(envelope["payloadType"], payload))
    # Seals made through v0.102.x cover this older encoding.
    (folder / "seal.old.msg").write_bytes(
        b"DSSEv1" + struct.pack("<Q", len(kind)) + kind + struct.pack("<Q", len(payload)) + payload)
    (folder / "seal.sig").write_bytes(unbase64(entry["sig"]))
    (folder / "seal.crt").write_bytes(b"-----BEGIN CERTIFICATE-----\n"
                                      + base64.encodebytes(certificate)
                                      + b"-----END CERTIFICATE-----\n")


def custody(manifest, out):
    """The signature in the custody block, if there is one. The loop in step 3 checks it."""
    block = manifest.get("chain_of_custody")
    if block is None:
        return
    mark = manifest["self_authentication"]["certification"].get("signature")
    print("NOT CHECKED: custody events and the other statements of the custody block")
    if mark is None:
        return
    if mark["alg"] != "ed25519" or mark["signed"] != "hash_at_acquisition":
        stop(2, "a form of custody signature that this script does not know")
    acquired = block["acquisition"]["hash_at_acquisition"]
    if acquired != manifest["subject"]["capsule_hash"]:
        print("NOT CHECKED: the custody hash is not the capsule hash of this bundle")
    base = out / "signed" / "custody"
    base.with_suffix(".msg").write_bytes(acquired.encode())
    base.with_suffix(".sig").write_bytes(base64.b64decode(mark["signature_b64"]))
    base.with_suffix(".pem").write_bytes(mark["public_key_pem"].encode())


def check(bundle, out):
    with zipfile.ZipFile(bundle) as archive:
        entries = [i for i in archive.infolist() if not i.is_dir()]
        names = [i.filename for i in entries]
        need(len(names) == len(set(names)), "a file name appears twice")
        for i in entries:
            need(not stat.S_ISLNK(i.external_attr >> 16), "link: " + i.filename)
            need(not {"", ".", ".."} & set(i.filename.split("/"))
                 and i.filename.isprintable() and "\\" not in i.filename,
                 "unsafe name: " + ascii(i.filename))
        files = {n: archive.read(n) for n in names}

    manifest = load(files["manifest.json"])
    if manifest["schema_version"] != "0.1.0" or not isinstance(manifest["subject"], dict):
        stop(2, "not a one-run bundle of schema 0.1.0; this script does not know its rules")
    need(manifest["manifest_hash"] == "sha256:" + sha(canonical(
        {k: v for k, v in manifest.items() if k != "manifest_hash"})), "manifest_hash")
    listed = [a["path"] for a in manifest["artifacts"]]
    need(sorted([*listed, "manifest.json"]) == sorted(names), "files differ from the manifest")

    # Every statement: known type, one signature entry, and the subject it must have.
    envelopes = {n: load(files[n]) for n in names if n.startswith("attestations/")}
    signed = {s["envelope_path"]: s for s in manifest["signatures"]}
    need(set(envelopes) == set(signed) == {a["path"] for a in manifest["attestations"]}
         and len(signed) == len(manifest["signatures"]), "attestation index")
    said, statements = {}, {}
    for path, envelope in envelopes.items():
        statement = statements[path] = load(base64.b64decode(envelope["payload"]))
        kind = statement["predicateType"].removeprefix("https://novafabric.io/")
        if kind not in KINDS:
            stop(2, "unknown statement type " + ascii(kind))
        need(kind not in said, "two statements of one type")
        said[kind] = (path, statement["predicate"],
                      [s["digest"]["sha256"] for s in statement["subject"]])
    need({"runcapsule/v0", "lineage/v0"} <= set(said), "a required statement is missing")
    run = said["runcapsule/v0"][1]
    if "evidence-bundle-members/v0" not in said:
        need("members_statement" not in run, "the members statement is missing")
        stop(2, "older bundle: README.md, schemas/ and manifest.json are not signed")
    root = capsule_root({n[len("run-capsule/"):]: files[n] for n in names
                         if n.startswith("run-capsule/")})
    need(run["capsule_hash"] == manifest["subject"]["capsule_hash"] == "sha256:" + root,
         "capsule root")
    want = {"runcapsule/v0": lambda: root,
            "redaction-proof/v0": lambda: load(files["run-capsule/redaction-proof.json"])
            ["chain_hash"].removeprefix("sha256:"),
            "lineage/v0": lambda: sha(files["lineage-subgraph/edges.jsonl"]),
            "energy-receipts/v0": lambda: sha(files["run-capsule/energy-receipts.jsonl"]),
            "evidence-bundle-members/v0": lambda: sha(canonical(
                said["evidence-bundle-members/v0"][1]["members"]))}
    for kind, (path, _, subject) in said.items():
        need(subject == [want[kind]()], "subject of " + path)
    carried = {c["bundle_path"]: c["sha256"].removeprefix("sha256:")
               for c in run.get("not_covered_by_seal", []) if "bundle_path" in c}
    need(carried == {n: sha(files[n]) for n in names if n.startswith("derived/")}, "derived/")

    stated_digests(manifest, files, said, statements)

    # The members statement signs every other file and the manifest's fields.
    path, members, _ = said["evidence-bundle-members/v0"]
    need(path == OWN[0], "place of the members statement")
    need(members["members"] == {n: "sha256:" + sha(files[n]) for n in names
                                if n not in (*OWN, "manifest.json")}, "members")
    core = {k: v for k, v in manifest.items() if k != "manifest_hash"}
    for field, key in (("artifacts", "path"), ("attestations", "path"),
                       ("signatures", "envelope_path")):
        core[field] = [e for e in core[field] if e[key] not in OWN]
    need(members["manifest_core_sha256"] == "sha256:" + sha(canonical(core)), "manifest fields")
    # Nothing signs this statement's own entries, so allow only what the rest already tells.
    media = ("application/json", "application/octet-stream", "application/x-pem-file")
    digest = "sha256:" + sha(files[OWN[0]])
    own = {"artifacts": [{"path": n, "size_bytes": len(files[n]), "media_type": m,
                          "sha256": "sha256:" + sha(files[n])} for n, m in zip(OWN, media)],
           "attestations": [{"path": OWN[0], "subject_count": 1, "envelope_format": "DSSE",
                             "predicate_type": "https://novafabric.io/evidence-bundle-members/v0",
                             "subject_hashes": ["sha256:" + sha(canonical(members["members"]))],
                             "sha256": digest, "signature_refs": [OWN[1]]}]}
    for field, entries in own.items():
        need(sorted(canonical(e) for e in manifest[field] if e["path"] in OWN)
             == sorted(map(canonical, entries)), "unsigned " + field + " entry")
    mine = signed[OWN[0]]
    about = ("signer_identity", "signature_algorithm")
    need(set(mine) == {"envelope_path", "signature_path", "certificate_path", "signed_at", *about}
         and (mine["signature_path"], mine["certificate_path"]) == OWN[1:]
         and all(mine[k] == s.get(k) for s in signed.values() for k in about)
         and re.fullmatch("[0-9]{4}(-[0-9]{2}){2}T[0-9]{2}(:[0-9]{2}){2}Z", mine["signed_at"]),
         "unsigned signatures entry")

    # Unpack, and write what sha256sum and openssl need.
    for name, data in files.items():
        target = out / "files" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    (out / "SHA256SUMS").write_text("".join(
        a["sha256"].removeprefix("sha256:") + "  " + a["path"] + "\n"
        for a in manifest["artifacts"]), encoding="utf-8")
    (out / "signed").mkdir()
    for number, (path, envelope) in enumerate(sorted(envelopes.items())):
        signature = files[signed[path]["signature_path"]]
        need([base64.b64decode(s["sig"]) for s in envelope["signatures"]] == [signature],
             "signature file of " + path)
        base = out / "signed" / str(number)
        base.with_suffix(".msg").write_bytes(
            pae(envelope["payloadType"], base64.b64decode(envelope["payload"])))
        base.with_suffix(".sig").write_bytes(signature)
        base.with_suffix(".pem").write_bytes(files[signed[path]["certificate_path"]])
    custody(manifest, out)
    capsule_seal(files, out)
    for name in files:
        if name == "selection.json" or name.startswith("derived/"):
            print("NOT CHECKED: what", ascii(name), "says, and any signature written inside it")
    print("layout: OK,", len(files), "files,", len(envelopes), "signed statements")
    if "redaction-proof/v0" not in said:
        print("NOTE: no signed redaction statement")


if __name__ == "__main__":
    folder = pathlib.Path(sys.argv[2])
    folder.mkdir()  # refuses a folder that exists, so nothing old is mixed in
    try:
        check(sys.argv[1], folder)
    except Exception as error:  # anything unreadable is a failure, never a pass
        stop(1, "cannot read the bundle: " + repr(error))
```

Run it. `-I` keeps Python from importing anything from the current folder:

```bash
python3 -I check_layout.py bundle.zip checked
```

Go on only after `layout: OK`. `FAIL` means that the bundle does not agree with itself. `UNKNOWN`
means that this page does not cover that kind of bundle; it is not a pass.

## 3. Check the listed files and every signature

Save this as `check_signatures.sh`:

```bash
#!/usr/bin/env bash
# usage: check_signatures.sh <folder from step 2> <signer.pub.pem>
# optional: SEAL_CA=<CA of the capsule's sealer>  TSA_CA=<CA of the timestamp authority>
set -eu -o pipefail
pin=$(openssl pkey -pubin -in "$2" -outform DER | sha256sum)
(cd "$1/files" && sha256sum --check --strict --quiet ../SHA256SUMS)
echo "digests: OK"
for message in "$1"/signed/*.msg; do
  one=${message%.msg}
  openssl pkeyutl -verify -pubin -inkey "$one.pem" -rawin -in "$message" -sigfile "$one.sig"
  key=$(openssl pkey -pubin -in "$one.pem" -outform DER | sha256sum)
  [ "$key" = "$pin" ] || { echo "UNTRUSTED: $one.pem is not the key you were given"; exit 3; }
done
echo "signatures: OK, all by the key you were given"

seal=$1/seal
seal_signature() {  # the signature of the capsule's seal over the bytes in $1
  if openssl pkey -pubin -in "$seal/seal.pub" -noout -text | grep -q ED25519; then
    openssl pkeyutl -verify -pubin -inkey "$seal/seal.pub" -rawin -in "$1" -sigfile "$seal/seal.sig"
  else
    openssl dgst -sha256 -verify "$seal/seal.pub" -signature "$seal/seal.sig" "$1"
  fi >/dev/null 2>&1
}
if [ -d "$seal" ]; then
  openssl x509 -in "$seal/seal.crt" -pubkey -noout >"$seal/seal.pub"
  seal_signature "$seal/seal.msg" || seal_signature "$seal/seal.old.msg" ||
    { echo "FAIL: the signature of the capsule's seal does not verify"; exit 1; }
  if [ -z "${SEAL_CA:-}" ]; then
    echo "capsule seal: signature OK; NOT CHECKED: who holds its key (set SEAL_CA)"
  elif openssl verify -no-CApath -no-CAstore -CAfile "$SEAL_CA" "$seal/seal.crt" >/dev/null 2>&1; then
    echo "capsule seal: signature OK, certificate issued under SEAL_CA"
  else
    echo "UNTRUSTED: the seal's certificate does not verify under SEAL_CA"; exit 3
  fi
elif [ -n "${SEAL_CA:-}" ]; then
  echo "UNKNOWN: you gave SEAL_CA but the capsule carries no seal"; exit 2
fi

tokens=0
timestamp() {  # <RFC 3161 token> <the file it is over>
  [ -s "$1" ] || return 0
  tokens=$((tokens + 1))
  if [ -z "${TSA_CA:-}" ]; then
    echo "NOT CHECKED: the timestamp token over ${2##*/} (set TSA_CA)"
  elif openssl ts -verify -in "$1" -data "$2" -CAfile "$TSA_CA" >/dev/null 2>&1; then
    echo "timestamp over ${2##*/}: OK under TSA_CA"
    openssl ts -reply -in "$1" -text 2>/dev/null | grep "Time stamp:"
  else
    echo "FAIL: the timestamp token over ${2##*/} does not verify under TSA_CA"; exit 1
  fi
}
files=$1/files
timestamp "$files/manifest.dsse.tsr" "$files/attestations/run.intoto.json"
timestamp "$files/run-capsule/.seal/manifest.dsse.tsr" "$files/run-capsule/.seal/manifest.dsse"
if [ -n "${TSA_CA:-}" ] && [ "$tokens" = 0 ]; then
  echo "UNKNOWN: you gave TSA_CA but the bundle carries no timestamp token"; exit 2
fi
```

```bash
bash check_signatures.sh checked signer.pub.pem
SEAL_CA=seal-ca.crt TSA_CA=tsa-ca.crt bash check_signatures.sh checked signer.pub.pem
```

The bundle passes only when step 2 and step 3 both end with exit code `0`. Every signature of a
statement is compared with your key, because one statement can be signed again with another key
while the rest stay as they were. macOS ships LibreSSL, whose `pkeyutl` has no `-rawin`: install
OpenSSL 3.

A pass looks like this:

```text
$ python3 -I check_layout.py bundle.zip checked
NOT CHECKED: the secret scan recorded another digest for ['capsule.yaml']
NOT CHECKED: custody events and the other statements of the custody block
NOT CHECKED: capsule.yaml against the sealed manifest (no YAML reader here)
NOT CHECKED: the seal's log proof (nobody signed the log's root)
layout: OK, 54 files, 4 signed statements
$ bash check_signatures.sh checked signer.pub.pem
digests: OK
Signature Verified Successfully
Signature Verified Successfully
Signature Verified Successfully
Signature Verified Successfully
Signature Verified Successfully
signatures: OK, all by the key you were given
capsule seal: signature OK; NOT CHECKED: who holds its key (set SEAL_CA)
NOT CHECKED: the timestamp token over run.intoto.json (set TSA_CA)
```

## What each step finds

Tried on synthetic bundles of one run. A pass needs no network and no NovaFabric in the Python
that runs the check. "Standard tools" means `sha256sum --check` on the manifest's own
list and `openssl` on each signature, without step 2 and without a key from outside.

| What was done to the bundle | Standard tools | This page |
|---|---|---|
| Nothing | pass | pass |
| A record edited | **found** | found |
| A record edited, its digest and `manifest_hash` recomputed | not found | found |
| `manifest.json` edited, with or without a new `manifest_hash` | not found | found |
| One byte of a signature changed | **found** | found |
| A listed file missing | **found** | found |
| A file added | not found | found |
| The run statement signed again with another key | not found | found |
| Every statement signed again with another key | not found | untrusted signer (exit 3) |
| The members statement removed | not found | found |
| Unknown schema version, or an older bundle without a members statement | not found | unknown (exit 2) |
| A field changed in, or added to, the members statement's own entries in `manifest.json` | not found | found |
| A sealed file changed, then exported and signed again by the holder of the signer's key | not found | found |
| The seal's signature broken, then exported and signed by the holder of the signer's key | not found | found |
| The seal's certificate is not under your `SEAL_CA` | not found | untrusted (exit 3), only with `SEAL_CA` |
| A timestamp token is not under your `TSA_CA` | not found | found, only with `TSA_CA` |
| `signed_at` in its `signatures[]` entry replaced by another time | not found | **not found** |

The last row is a limit of the format. The members statement cannot sign its own entries in
`manifest.json`. Everything else in them can be worked out from signed facts, so step 2 refuses
any other field or value. A time cannot be compared safely: a corrected clock can put an honest
entry before the others. That `signed_at` is stated, not signed, and `nova verify` never shows it. Trust the key you
compared, not a name or time written in `manifest.json`.

## What it cannot check

- **`capsule.yaml` against the sealed manifest.** Python's standard library reads no YAML. The
  digests of the other sealed files are checked.
- **The seal's log proof** (`run-capsule/.seal/log-entry.json`). It carries its own root, which
  nobody signed. Only the sealer's log can confirm it.
- **Custody events.** They come from the exporter's audit log, which is not in the bundle.
- **Digests of things the bundle does not hold**, such as the package and model digests written
  in `env.lock` or in captured records, the digests of files the run statement lists as left out,
  and the secret scan's digest of a file changed after it.
- **Signatures written inside captured or `derived/` files.**
- **Who changed a scan record.** A `redaction-proof.json` that does not match its own
  `chain_hash` is reported as a `NOTE`, not as a failure.
- **Whether a certificate was revoked.** Nothing here goes online.
- **Sigstore and Rekor entries.** An export with `--sigstore` or `--dsse` keeps them outside the ZIP.
- **Bundles of several runs, bundles from before v0.107.0 and unknown schema versions**: step 2
  answers `UNKNOWN`.

## What a pass does not show

- **Who holds a key.** You know that the key you were given signed the bundle, and, with
  `SEAL_CA`, that the sealer's certificate was issued under it.
- **When it was signed.** Times in the bundle are the exporter's own. A verified timestamp token
  shows only that the file it is over existed at that time.
- **That the record is complete or true.** A file changed before it was sealed or exported is
  signed as it was.
- **What another ZIP reader would unpack.** Read the records in `checked/files/`, which are the
  bytes that were checked.
- **Compliance with any law or standard.**

The rules this page follows are the bundle's own `README.md` and
[Sealing and verification](architecture/sealing-and-verification.md#what-is-in-the-bundle). A
mistake in those rules would pass here too. This is not an outside audit.
