import pytest


_PROFILES = (
    "Minimal",
    "Standard",
    "Extended",
)


def pytest_addoption(parser):
    parser.addoption(
        "--ecu-profile",
        choices=_PROFILES,
        default=None,
        help="Target ECU configuration profile under test.",
    )


@pytest.fixture
def ecu_profile(request):
    profile = request.config.getoption("--ecu-profile")
    if profile is None:
        pytest.fail(
            "Select the target ECU profile with --ecu-profile.",
            pytrace=False,
        )
    return profile
