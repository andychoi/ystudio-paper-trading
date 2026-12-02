import pytest


@pytest.fixture(scope="session")
def chromium():
    """report.write는 차트 PNG를 Playwright Chromium으로 굽는다. 없는 환경에서는 그 테스트만 건너뛴다."""
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            pw.chromium.launch().close()
    except Exception as e:  # ImportError, 브라우저 미설치 등
        pytest.skip(f"Playwright Chromium으로 차트 PNG를 구울 수 없다: {str(e).splitlines()[0]}")
