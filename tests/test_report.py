
import pytest

from paper import guards, report


@pytest.mark.parametrize("word,pair,out", [("1,331.5원", "으로/로", "1,331.5원으로"), ("-0.86%", "이다/다", "-0.86%다"),
                                           ("KODEX 200 (069500)", "이/가", "KODEX 200 (069500)이"),
                                           ("SCHD", "이/가", "SCHD가"), ("서울", "으로/로", "서울로")])
def test_particles_follow_the_last_sound(word, pair, out):
    assert report._j(word, pair) == out


def test_guard_catches_advice_and_private_terms():
    assert guards.problems("지금 매수하세요", "40s")
    assert guards.problems("GitHub에 올렸다", "40s")
    assert guards.problems("30대편 참조", "40s")
    assert not guards.problems("본 자료는 투자 조언이 아닙니다.", "40s")
