# Isolated model-free qualification; does not extend the production API image.
FROM python:3.11-slim AS markdown
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HOME=/tmp
WORKDIR /proof
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt && python -m pip check
COPY proof.py fixture.md ./
USER 65532:65532
CMD ["python", "/proof/proof.py"]

# Isolated native text-layer PDF qualification, no model or OCR extras.
FROM markdown AS native-pdf
USER root
COPY requirements-native-pdf.txt .
RUN python -m pip install --no-cache-dir -r requirements-native-pdf.txt && python -m pip check
COPY proof_native_pdf.py ./
USER 65532:65532
CMD ["python", "/proof/proof_native_pdf.py"]

# Separate Office qualification; no PDF, OCR or local-model extras required.
FROM markdown AS office
USER root
COPY requirements-office.txt .
RUN python -m pip install --no-cache-dir -r requirements-office.txt && python -m pip check
COPY proof_office.py ./
USER 65532:65532
CMD ["python", "/proof/proof_office.py"]

# CPU layout/table model proof; no OCR or GPU runtime extras.
FROM native-pdf AS advanced-cpu
USER root
COPY requirements-advanced-cpu.txt .
RUN python -m pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu 'torch==2.8.0+cpu' 'torchvision==0.23.0+cpu' && \
    python -m pip install --no-cache-dir -r requirements-advanced-cpu.txt && python -m pip check
COPY advanced-model-candidates.json layout_profiles.py test_layout_profiles.py proof_advanced_cpu.py heron_label_compatibility.py test_heron_label_compatibility.py verify_tableformer_dependencies.py test_picture_text_serialization.py proof_chunk_conservation.py test_chunk_conservation.py proof_multipage.py proof_semantic_layout.py test_semantic_layout.py semantic_corpus.py test_semantic_corpus.py layout_stage_observation.py test_layout_stage_observation.py verify_calibration_handoff.py test_calibration_handoff_verification.py ./
RUN python -m unittest -v test_heron_label_compatibility test_picture_text_serialization test_chunk_conservation test_layout_profiles test_semantic_layout test_semantic_corpus test_layout_stage_observation test_calibration_handoff_verification
ENV DOCLING_SECURITY_REFUSE_UNPINNED_REMOTE_CODE=1
USER 65532:65532
RUN python /proof/verify_tableformer_dependencies.py
CMD ["python", "/proof/proof_advanced_cpu.py"]
