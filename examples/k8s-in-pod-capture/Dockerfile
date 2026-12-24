# NovaFabric of this tree with an example agent (experimental, a throwaway test image).
#
# Built by scripts/k8s_in_pod_kind_smoke.sh, which puts the wheel, the locked versions and
# these files into one directory.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

COPY novafabric-*.whl constraints.txt /tmp/wheel/
RUN python -m pip install --no-cache-dir --constraint /tmp/wheel/constraints.txt \
        /tmp/wheel/novafabric-*.whl openai mcp \
    && rm -rf /tmp/wheel
COPY agent.py call_model.sh stand_ins.py check_export.py novaseal.yaml /opt/example/

# No home directory and nothing it owns: whatever it writes has to go to a volume.
USER 1000:1000
