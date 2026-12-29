# hamexam

A ham-radio licence exam trainer for the CardputerZero (cp0 app).

Study for and simulate the official amateur-radio written exams:

- US (NCVEC, public domain): Technician (35 questions, pass 26), General (35,
  pass 26) and Extra (50, pass 37). The pass mark is 74%.
- Canada (ISED, Crown copyright): Basic (100 questions) and Advanced (50), in
  English or French. 70% to pass, 80% for honours.

Pick an exam (for Canada, also pick English or French), then choose:

- Study by section: go through one group's questions and see the answer after
  each pick.
- Simulate exam: a shuffled sitting with questions drawn from every section in
  proportion (largest-remainder sampling) and the options reordered. It is
  graded with a per-section breakdown, and you can review your answers.
- Last result: your most recent simulated score.
- Bookmarks: questions you marked with `M`.

Question card keys: `1`-`4` answer (the options are numbered), `N` next,
`←/→` prev/next, `↑/↓` scroll, `M` bookmark, `G` open a figure (US pool),
`Enter` submit (in a simulation), `Esc` back.

Bookmarks and the last result are saved in `~/.config/cp0/hamexam.json`.

## Data

`data/` holds the question banks, built by `convert.py` from the public-domain
NCVEC pools and the ISED delimited banks. See `data/SOURCES.md` for where they
come from and `data/Apache-2.0.txt` for the upstream packaging licence. To
rebuild them (needs Pillow), point `convert.py` at a checkout that contains
`HamExamUSZero/` and `HamExamCanZero/`:

    python3 apps/hamexam/convert.py SRC_DIR

`exam.py` holds the exam logic with no UI code. Run it directly for its
self-test.

## Licensing and non-commercial notice

The US pools are public domain (NCVEC). The Canadian Basic and Advanced banks
are Crown copyright, reproduced here for free, non-commercial study with
attribution only. Do not sell or commercially distribute the Canadian
exam modes or their question text. This app is independent of NCVEC, ISED and
the Government of Canada.
