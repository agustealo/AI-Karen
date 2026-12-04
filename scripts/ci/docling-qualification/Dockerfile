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
