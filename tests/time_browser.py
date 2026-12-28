"""Run on a local authenticated Playwright page with the panel loaded."""
def check_zones(page):
    original = page
    for zone, winter, summer in [
        ("UTC", 12, 12), ("Europe/Istanbul", 15, 15), ("America/New_York", 7, 8)
    ]:
        page = original.context.browser.new_page(timezone_id=zone, storage_state=original.context.storage_state())
        page.goto(original.url)
        page.wait_for_selector("#global-nav a")
        for month, hour in [("01", winter), ("07", summer)]:
            stamp = f"2025-{month}-15T12:00:00Z"
            expected = f"2025-{month}-15T{hour:02}:00:00Z"
            assert page.evaluate("""([z,t,v])=>zone===z && fmt(t)===new Intl.DateTimeFormat(
                locale,{dateStyle:'short',timeStyle:'medium',timeZone:'UTC'}).format(new Date(v))""",
                [zone, stamp, expected])
        page.close()
        print(zone, "OK")
