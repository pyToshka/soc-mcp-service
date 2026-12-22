CDK := npx --yes aws-cdk@2.1151.0

.NOTPARALLEL:
.PHONY: check package synth bootstrap diff deploy-data deploy-service destroy gc clean

check:
	uv lock --check
	uv sync --frozen
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy
	uv run pytest -q
	uv run --isolated --no-default-groups python -c "import soc_mcp.server"
	shellcheck scripts/load-documents.sh

package:
	rm -rf build/package
	uv sync --locked
	uv export --quiet --locked --no-default-groups --no-emit-project --output-file build/requirements.txt
	uv pip install --python .venv --python-platform aarch64-manylinux2014 --only-binary :all: --target build/package --requirements build/requirements.txt
	mkdir build/package/soc_mcp
	cp main.py build/package
	cp soc_mcp/*.py build/package/soc_mcp
	chmod -R a+rX build/package

synth: package
	$(CDK) synth --quiet

bootstrap: package
	$(CDK) bootstrap

diff: package
	$(CDK) diff

deploy-data: package
	$(CDK) deploy SocMcpData --require-approval any-change

deploy-service: package
	$(CDK) deploy SocMcpService --require-approval any-change

destroy: package
	$(CDK) destroy --all

gc: package
	$(CDK) gc --unstable=gc --type=s3

clean:
	rm -rf build cdk.out
