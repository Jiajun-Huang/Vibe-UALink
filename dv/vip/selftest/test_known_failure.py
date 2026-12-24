"""known_failure accepts the known failure and nothing else."""
import pytest

pytest_plugins = "pytester"

CASES = {
    "known": ('raise SimFailure([("T", "1 errors, first: [TL-X-1] bad")])', dict(xfailed=1)),
    "fixed": ("pass", dict(failed=1)),                                                 # strict: remove the marker
    "other_failure": ('raise SimFailure([("T", "[TL-X-1] bad"), ("U", "timeout")])', dict(failed=1)),
    "build_error": ("raise SystemExit(1)", dict(failed=1)),
    "python_error": ("raise ValueError", dict(failed=1)),
}


@pytest.mark.parametrize("name", CASES)
def test_known_failure(pytester, name):
    body, outcome = CASES[name]
    pytester.makepyfile(test_inner=f"""
        import pytest
        from ualink_vip.known import known_failure
        from ualink_vip.sim import SimFailure

        @pytest.mark.parametrize("np", [1])
        @known_failure(1, "TL-X-1")
        def test_it(np):
            {body}
    """)
    pytester.runpytest("-p", "no:cacheprovider").assert_outcomes(**outcome)
