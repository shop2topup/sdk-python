"""error_codes.py is generated from spec/error-catalog.json and must not drift (contract ruling 10.12)."""

from __future__ import annotations

import importlib.util
import os
import unittest
from typing import Any

from _helpers import PY_ROOT, load_spec_json

from shop2topup import ErrorCode, Shop2TopupError
from shop2topup.error_codes import SDK_ERRORS, SERVER_ERRORS


def _generator() -> Any:
    path = os.path.join(PY_ROOT, "scripts", "gen_error_codes.py")
    spec = importlib.util.spec_from_file_location("gen_error_codes", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ErrorCodeTests(unittest.TestCase):
    def test_generated_module_matches_the_catalog_file(self) -> None:
        # fails if spec/error-catalog.json changes and the constants are not regenerated
        expected = _generator().render(load_spec_json("error-catalog.json"))
        with open(os.path.join(PY_ROOT, "src", "shop2topup", "error_codes.py"), "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), expected, "run python/scripts/gen_error_codes.py")

    def test_every_catalog_and_sdk_code_is_a_constant_with_its_facts(self) -> None:
        catalog = load_spec_json("error-catalog.json")
        self.assertEqual((len(catalog["codes"]), len(catalog["sdkCodes"])), (43, 12))
        for entry in catalog["codes"]:
            self.assertEqual(getattr(ErrorCode, entry["code"]), entry["code"])
            self.assertEqual(SERVER_ERRORS[entry["code"]]["action"], entry.get("action"))
        for entry in catalog["sdkCodes"]:
            self.assertEqual(getattr(ErrorCode, entry["code"]), entry["code"])
            self.assertEqual(SDK_ERRORS[entry["code"]]["action"], entry["action"])
            self.assertEqual(SDK_ERRORS[entry["code"]]["retryable"], entry["retryable"])

    def test_catalog_codes_equal_the_openapi_root_catalog(self) -> None:
        openapi = load_spec_json("openapi.json")["x-error-catalog"]
        self.assertEqual(load_spec_json("error-catalog.json")["codes"], openapi)

    def test_error_is_an_exception(self) -> None:
        self.assertTrue(issubclass(Shop2TopupError, Exception))


if __name__ == "__main__":
    unittest.main()
