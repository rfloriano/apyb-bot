# `sam build` chama build-Funcao (BuildMethod: makefile) com ARTIFACTS_DIR definido.
# As dependências são instaladas como wheels de Linux x86_64, então o build é igual em macOS, Linux ou CI.
PYTHON ?= python3
PLATAFORMAS = --platform manylinux2014_x86_64 --platform manylinux_2_28_x86_64 --platform manylinux_2_34_x86_64

build-Funcao:
	$(PYTHON) -m pip install --quiet --target "$(ARTIFACTS_DIR)" $(PLATAFORMAS) \
		--implementation cp --python-version 3.12 --only-binary=:all: -r requirements-lambda.txt
	rsync -a --exclude '__pycache__' apyb "$(ARTIFACTS_DIR)/"

requirements-lambda.txt: requirements-lambda.in
	uv pip compile requirements-lambda.in -o requirements-lambda.txt --python-version 3.12 \
		--python-platform x86_64-unknown-linux-gnu
