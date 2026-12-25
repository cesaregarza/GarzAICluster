"""Check Valley Table's KSOPS references without opening any Secret files."""

import unittest
from pathlib import Path

from ruamel.yaml import YAML


ROOT = Path(__file__).resolve().parents[1]


class McAllenSecretsTests(unittest.TestCase):
    def test_dedicated_credentials_are_generated_in_the_web_namespace(self):
        yaml = YAML(typ="safe")
        apps = ROOT / "argocd/applications"
        secrets = yaml.load(apps / "garz-ai-secrets.yaml")["spec"]
        web = yaml.load(apps / "mcallen.yaml")["spec"]
        self.assertEqual(secrets["destination"], web["destination"])
        directory = ROOT / secrets["source"]["path"]
        config = yaml.load(directory / "kustomization.yaml")
        self.assertEqual(config["namespace"], web["destination"]["namespace"])
        self.assertIn("ksops.yaml", config["generators"])
        files = yaml.load(directory / "ksops.yaml")["files"]
        for name in ("mcallen-embeddings.enc.yaml", "mcallen-jev.enc.yaml", "mcallen-google-isochrones.enc.yaml",
                     "mcallen-tables.enc.yaml"):
            with self.subTest(name=name):
                self.assertEqual(files.count(name), 1)
                self.assertTrue((directory / name).is_file())
