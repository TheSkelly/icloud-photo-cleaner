# End-to-end check

Runs the real app against a fake iCloud (`fake_icloud.py`) and clicks through
every feature with Playwright: sign-in, 2FA (wrong code, spaced code, text
message), every filter and sort, albums (including "Not in any album"), dry
run, real delete, rescan, relaunch from the saved session, sign out.

```bash
export QA_ICLOUD_STATE=/tmp/qa/icloud.json; H=/tmp/qa/home
python qa/expected.py > /tmp/qa/exp.json
python qa/run_app.py --home $H &                       # then:
node qa/ui_check.js 8822 /tmp/qa/exp.json /tmp/qa full
# restart run_app.py (QA_PAGE_DELAY=0.4 shows the saved copy), then:
node qa/ui_check.js 8822 /tmp/qa/exp.json /tmp/qa relaunch
# restart again, then:
node qa/ui_check.js 8822 /tmp/qa/exp.json /tmp/qa after-signout
```
