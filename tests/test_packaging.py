"""Release files: versions, links that work on PyPI, PyPI install lines."""
import json
import re
import sys
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "src"))

from thrifty_search import __version__

REPO = "https://github.com/krishnarohitreddy/thrifty-search"


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


class PackagingTest(unittest.TestCase):
    def test_versions_agree(self):
        project = tomllib.loads(read("pyproject.toml"))["project"]
        server = json.loads(read("server.json"))
        self.assertEqual({project["version"], server["version"]}, {__version__})

    def test_readme_links_are_absolute_and_exist(self):
        links = re.findall(r"\]\(([^)\s]+)\)", read("README.md"))
        self.assertTrue(links)
        for link in links:
            self.assertTrue(link.startswith("https://"), link)
            if link.startswith(f"{REPO}/blob/main/"):
                path = link.removeprefix(f"{REPO}/blob/main/").split("#")[0]
                self.assertTrue((ROOT / path).is_file(), link)

    # the package is on PyPI since 0.1.0; see docs/publishing.md
    def test_installs_from_pypi_point_at_the_real_package(self):
        packages = json.loads(read("server.json"))["packages"]
        self.assertEqual(len(packages), 1)
        package = packages[0]
        self.assertEqual(package["registryType"], "pypi")
        self.assertEqual(package["registryBaseUrl"], "https://pypi.org")
        self.assertEqual(package["identifier"], "thrifty-search")
        self.assertEqual(package["version"], __version__)
        pattern = re.compile(r"(pip|pipx|uv tool) install\s+"
                             r"['\"]?thrifty-search")
        for page in (ROOT / "README.md", ROOT / "docs" / "installation.md"):
            self.assertIsNotNone(pattern.search(page.read_text("utf-8")),
                                 page)

    def test_release_runs_only_on_a_published_release(self):
        workflow = read(".github/workflows/release.yml")
        triggers = workflow.split("\non:\n")[1].split("\npermissions:")[0]
        self.assertEqual(triggers.split(), ["release:", "types:", "[published]"])
        self.assertNotIn("secrets.", workflow)


if __name__ == "__main__":
    unittest.main()
