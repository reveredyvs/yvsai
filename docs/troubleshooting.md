# Troubleshooting

`yvsai doctor` checks the install, the
providers, the extensions and the system from the shell. It starts nothing,
so it works when the app will not open, and it names the fix for each
problem. `-v` adds the detail, and `--json` gives the same report for a bug
report. It exits `1` when something is broken.

`/doctor` is the same check in the app. Enter on a row runs its fix, the
last row hands what is left to the model, and `/doctor save` writes the
report to a file without sending it. A quick check also runs by itself:
after a start that did not end cleanly, when a feature fails, after an
update, and once a day. It speaks only when it finds a problem.
