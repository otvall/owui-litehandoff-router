"""Reopen a saved single-route Visualizer response in the disposable Chromium fixture."""

import argparse
from pathlib import Path
from uuid import UUID

from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait


def find_widget(driver):
    driver.switch_to.default_content()
    for frame in driver.find_elements(By.TAG_NAME, "iframe"):
        driver.switch_to.frame(frame)
        if driver.find_elements(By.ID, "vg-toggle"):
            return True
        driver.switch_to.default_content()
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("chat_id", type=UUID)
    args = parser.parse_args()
    base = "http://127.0.0.1:8080"
    options = webdriver.ChromeOptions()
    for flag in ("--headless", "--no-sandbox", "--disable-dev-shm-usage", "--window-size=1280,950"):
        options.add_argument(flag)
    with webdriver.Chrome(options=options, service=Service("/usr/bin/chromedriver")) as browser:
        browser.get(base)
        token = Path("/tmp/lhr-browser-token").read_text().strip()
        browser.execute_script("localStorage.setItem('token', arguments[0])", token)
        browser.get(f"{base}/c/{args.chat_id}")
        for visit in range(2):
            if visit:
                browser.refresh()
            WebDriverWait(browser, 35).until(find_widget)
            browser.switch_to.default_content()
            browser.find_element(By.TAG_NAME, "body").send_keys(Keys.ESCAPE)
            WebDriverWait(browser, 10).until(find_widget)
            assert browser.find_element(By.ID, "vg-svg").is_displayed()
            browser.find_element(By.ID, "vg-toggle").click()
            assert browser.find_element(By.ID, "vg-state").text == "STATE=1"
            print("Visible and interactive", visit + 1)
            browser.switch_to.default_content()


if __name__ == "__main__":
    main()
