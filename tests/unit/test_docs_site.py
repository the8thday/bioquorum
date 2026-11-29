from pathlib import Path

from scripts.build_docs import build


def test_offline_guide_links_resolve_under_a_subpath(tmp_path: Path):
    repo = tmp_path / "repo"
    docs = repo / "docs"
    docs.mkdir(parents=True)
    (docs / "index.md").write_text("# Guide\n\n[Install](install.md#setup)\n")
    (docs / "install.md").write_text("# Install\n\n## Setup\n\nDetails.\n")
    logo = repo / "web/public/logo.svg"
    logo.parent.mkdir(parents=True)
    logo.write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
    (repo / "README.md").write_text(
        '<div align="center">\n\n# ![BioQuorum](web/public/logo.svg)\n\n</div>\n\nBody.'
    )
    out = tmp_path / "site"
    build(repo, out)
    assert 'href="install.html#setup"' in (out / "index.html").read_text()
    assert 'id="setup"' in (out / "install.html").read_text()
    readme = (out / "project/README.html").read_text()
    assert (
        '<h1 id="bioquorum" align="center"><img src="../assets/web/public/logo.svg" alt="BioQuorum" /></h1>'
        in readme
    )
    assert "<title>BioQuorum · BioQuorum</title>" in readme
    assert (out / "assets/web/public/logo.svg").read_bytes() == logo.read_bytes()


def test_offline_comparison_example_is_available_in_the_built_handbook(tmp_path):
    repo = tmp_path / "repo"
    docs = repo / "docs"
    docs.mkdir(parents=True)
    example = repo / "examples/v1.1/public.html"
    example.parent.mkdir(parents=True)
    example.write_text("<!doctype html><title>Method comparison</title>")
    (docs / "index.md").write_text("[Open comparison](../examples/v1.1/public.html)")
    out = tmp_path / "site"
    build(repo, out)
    assert (out / "assets/examples/v1.1/public.html").read_bytes() == example.read_bytes()
