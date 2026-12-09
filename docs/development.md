# Working on the suite

How the tests are arranged, and which ones you can rely on without a SAP system to talk to.

## The offline tests are worth keeping green

[tests/test_sap_parse.py](../tests/test_sap_parse.py),
[tests/test_cases.py](../tests/test_cases.py),
[tests/test_time_window.py](../tests/test_time_window.py) and
[tests/test_result_csv.py](../tests/test_result_csv.py) need no SAP system and run
in about a second. They cover the logic most likely to be silently wrong —
date-format handling, authorization-object matching, denial-phrase detection,
Gateway row attribution, and the result sheet's column layout.

Gateway attribution is tested against a grid captured from the live system, with
two rows for the test user and one for another user: the tests pin down that
another user's error is never attributed to this test, and that the same user's
error from a previous day does not count towards today's window. Both are
mistakes that would produce a confidently wrong `Failed`.

The phrase tests are subtle: `"No failed authorization checks found"` *contains* the
substring `"failed authorization check"`, and SAP's real denial message is
`"No authorization for company code 1000"`. A naive whole-screen substring
search gets both backwards, which would make real denials read as clean. The
parser classifies line by line with the clean phrase winning inside its own
line, and the tests pin that behaviour down.

They also cover the two text parsers that read the Web GUI footer, including the
non-breaking-space separator and the "Type = Transaction" ALV column that a
naive pattern mistakes for it. Those live in
[fiori/sap_parse.py](../fiori/sap_parse.py) rather than in `webgui.py` precisely so
they can be tested against captured screens instead of a live system.

---

[← back to the README](../README.md)
