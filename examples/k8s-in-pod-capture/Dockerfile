# NovaFabric of this tree with an example agent (experimental, a throwaway test image).
#
# Built by scripts/k8s_in_pod_kind_smoke.sh, which puts the wheel, the locked and hashed
# requirements and these files into one directory.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

COPY novafabric-*.whl requirements.txt /tmp/wheel/
# Each download is checked against its hash in uv.lock. The wheel was just built from this
# tree and has no recorded hash, so it goes in alone and pip checks that nothing is missing.
RUN python -m pip install --no-cache-dir --require-hashes -r /tmp/wheel/requirements.txt \
    && python -m pip install --no-cache-dir --no-deps /tmp/wheel/novafabric-*.whl \
    && python -m pip check \
    && rm -rf /tmp/wheel
COPY agent.py call_model.sh stand_ins.py check_export.py novaseal.yaml /opt/example/

# No home directory and nothing it owns: whatever it writes has to go to a volume.
USER 1000:1000
