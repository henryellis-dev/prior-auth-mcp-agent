from pathlib import Path

import pytest

from priorauth.criteria import load_policies
from priorauth.fhir import MemoryFHIR
from priorauth.sample import TODAY, resources
from priorauth.tools import Gateway, MockPayer

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def policies():
    return load_policies(ROOT / "policies")


@pytest.fixture
def fhir():
    return MemoryFHIR(resources())


@pytest.fixture
def make_gateway(fhir, policies):
    payer = MockPayer()

    def make(case_id: str, patient: str) -> Gateway:
        return Gateway(case_id, patient, fhir, policies, TODAY, payer)

    make.payer = payer
    return make
