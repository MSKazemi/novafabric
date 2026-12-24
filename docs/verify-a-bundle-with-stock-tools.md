# Check an Evidence Bundle without NovaFabric

*Status: works today, for a bundle of one run.*

Someone gave you a `bundle.zip`. This page checks it offline with `sha256sum`, OpenSSL 3 and
Python 3's standard library. Nothing from NovaFabric is installed or imported.

**Standard tools alone cannot check a whole bundle.** `sha256sum` and `openssl` check the listed
files and the signatures. They do not see an added file, or an edited manifest whose hash was
recomputed. Those checks need to know the bundle's layout, so step 2 is a short script you can
read. With NovaFabric installed, `nova verify bundle.zip --public-key signer.pub.pem` does this
and more.

## 1. Get the signer's key from outside the bundle

The bundle contains the keys that check it, so a forger can put their own there. Ask the signer,
over a channel you trust, for their public key (`~/.novafabric/keys/signing_key.pub.pem` after
`nova init`), and save it as `signer.pub.pem` next to the bundle.

## 2. Check the layout and unpack

Save this as `check_layout.py`:

```python
"""Check an Evidence Bundle's layout and unpack it. Exit 0 pass, 1 fail, 2 unknown."""
import base64, hashlib, json, pathlib, re, stat, sys, zipfile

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
    said = {}
    for path, envelope in envelopes.items():
        statement = load(base64.b64decode(envelope["payload"]))
        kind = statement["predicateType"].removeprefix("https://novafabric.io/")
        if kind not in KINDS:
            stop(2, "unknown statement type " + ascii(kind))
        need(kind not in said, "two statements of one type")
        said[kind] = (path, statement["predicate"],
                      [s["digest"]["sha256"] for s in statement["subject"]])
    need({"runcapsule/v0", "lineage/v0"} <= set(said), "a required statement is missing")
    run = said["runcapsule/v0"][1]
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

    # The members statement signs every other file and the manifest's fields.
    if "evidence-bundle-members/v0" not in said:
        need("members_statement" not in run, "the members statement is missing")
        stop(2, "older bundle: README.md, schemas/ and manifest.json are not signed")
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
        kind, body = envelope["payloadType"].encode(), base64.b64decode(envelope["payload"])
        signature = files[signed[path]["signature_path"]]
        need([base64.b64decode(s["sig"]) for s in envelope["signatures"]] == [signature],
             "signature file of " + path)
        base = out / "signed" / str(number)
        base.with_suffix(".msg").write_bytes(
            b"DSSEv1 %d %s %d %s" % (len(kind), kind, len(body), body))
        base.with_suffix(".sig").write_bytes(signature)
        base.with_suffix(".pem").write_bytes(files[signed[path]["certificate_path"]])
    print("layout: OK,", len(files), "files,", len(envelopes), "signed statements")
    for note in ("manifest.dsse.tsr", "selection.json"):
        if note in files:
            print("NOT CHECKED:", note)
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

## 3. Check the digests and the signatures

Save this as `check_signatures.sh`:

```bash
#!/usr/bin/env bash
# usage: check_signatures.sh <folder from step 2> <signer.pub.pem>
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
```

```bash
bash check_signatures.sh checked signer.pub.pem
```

The bundle passes only when step 2 and step 3 both end with exit code `0`. Every signature is
compared with your key, because one statement can be signed again with another key while the
rest stay as they were. macOS ships LibreSSL, whose `pkeyutl` has no `-rawin`: install OpenSSL 3.

A pass looks like this:

```text
$ python3 -I check_layout.py bundle.zip checked
layout: OK, 51 files, 4 signed statements
$ bash check_signatures.sh checked signer.pub.pem
digests: OK
Signature Verified Successfully
Signature Verified Successfully
Signature Verified Successfully
Signature Verified Successfully
signatures: OK, all by the key you were given
```

## What each step finds

Measured on a synthetic bundle of one run, with the network switched off and no NovaFabric in
the Python that ran the check. "Standard tools" means `sha256sum --check` on the manifest's own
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
| `signed_at` in its `signatures[]` entry replaced by another time | not found | **not found** |

The last row is a limit of the format. The members statement cannot sign its own entries in
`manifest.json`. Everything else in them can be worked out from signed facts, so step 2 refuses
any other field or value. A time cannot be compared safely: a corrected clock can put an honest
entry before the others. That `signed_at` is stated, not signed, and `nova verify` never shows it. Trust the key you
compared, not a name or time written in `manifest.json`.

## What a pass does not show

- **Who holds the key.** You know that the key you were given signed the bundle.
- **When it was signed.** Times in the bundle are the exporter's own. A timestamp token, if there
  is one, is reported as not checked.
- **That the record is complete or true.** A file changed before the export is signed as it was.
- **That the capsule's own seal is valid.** `run-capsule/.seal/` is covered as files only; its
  signature and log proof are not checked here.
- **Compliance with any law or standard.**
The rules this page follows are the bundle's own `README.md` and
[Sealing and verification](architecture/sealing-and-verification.md#what-is-in-the-bundle). A
mistake in those rules would pass here too. This is not an outside audit.
