# Ray image with the NovaFabric wheel of this tree (experimental, a throwaway test image).
#
# Built by scripts/kuberay_rayjob_smoke.sh, which puts the wheel next to these files.
# Keep the Ray release equal to `rayVersion` in rayjob.yaml.
FROM rayproject/ray:2.61.0-py312-cpu@sha256:2d7576fad6cb1db61300f523ea0aed4c4027530e24d9ca5982cc3e78b18bbd4b

USER ray
COPY --chown=1000:100 novafabric-*.whl \
    job.py check_export.py faults.py check_faults.py matrix.py check_matrix.py \
    /home/ray/nova-rayjob/
# Ray's own packages are kept: pip adds only what the wheel lacks. What came out is
# recorded in the image, and every capsule records its environment in env.lock.
RUN python -m pip install --no-cache-dir /home/ray/nova-rayjob/novafabric-*.whl \
    && python -c "import ray, novafabric.adapters.ray_core" \
    && python -m pip freeze > /home/ray/nova-rayjob.freeze.txt
