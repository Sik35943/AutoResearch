FROM python:3.12-slim-bookworm
ENV MPLBACKEND=Agg MPLCONFIGDIR=/work PYTHONDONTWRITEBYTECODE=1 \
    OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
RUN apt-get update && apt-get install --no-install-recommends -y \
      texlive-latex-base texlive-latex-recommended fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
RUN python -m pip install --no-cache-dir --only-binary=:all: \
    sympy==1.14.0 mpmath==1.3.0 numpy==2.5.5 scipy==1.18.1 matplotlib==3.11.2
WORKDIR /work
USER 65534:65534
CMD ["python", "-I", "-c", "import sympy, mpmath, numpy, scipy, matplotlib; print('Scientific sandbox ready')"]
