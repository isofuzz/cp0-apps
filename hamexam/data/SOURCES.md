# Question pools and figures

Rebuilt by `apps/hamexam/convert.py` from the reference clones below.

---

## United States

# Question pools and figures

The NCVEC Question Pool Committee released these pools into the public domain.
The [NCVEC pools](https://ncvec.org/index.php/amateur-question-pools) and
[ARRL VEC pool page](https://www.arrl.org/question-pools) provide original pools,
syllabi, figures, and errata.

| Pool | Committed snapshot | Questions | Sections | Figures |
| --- | --- | ---: | ---: | ---: |
| Technician, July 2026–June 2030 | `technician-2026-2030.json` | 409 | 35 | 3 |
| General, July 2023–June 2027 | `general-2023-2027.json` | 423 | 35 | 1 |
| Extra, July 2024–June 2028 | `extra-2024-2028.json` | 599 | 50 | 10 |

The unmodified JSON snapshots and corresponding PNGs came from
[HamExamTrainer](https://github.com/gregweir/HamExamTrainer/tree/f1cae15bf43225d284f8c1acdeb18c03c047d221/data/raw/us)
and its generated `dist/figures/us-tech`, `us-general` and `us-extra` directories.
[HamExamTrainer’s source notes](https://github.com/gregweir/HamExamTrainer/blob/f1cae15bf43225d284f8c1acdeb18c03c047d221/data/raw/SOURCES.md)
credit [Russ Olsen’s ham_radio_question_pool project](https://github.com/russolsen/ham_radio_question_pool)
for packaging the public-domain NCVEC data. Its [Apache-2.0 license](Apache-2.0.txt)
is included here. This app changes the payload layout and resizes and quantizes the
figures during the build. The committed snapshots retain the original wording,
answer order, answer keys and references.


---

## Canada

# ISED question banks

These verbatim UTF-8 source files come from [HamExamTrainer's source snapshot and provenance notes](https://github.com/gregweir/HamExamTrainer/blob/master/data/raw/SOURCES.md). Innovation, Science and Economic Development Canada (ISED), Government of Canada, publishes the official delimited text at its [Amateur Radio Operator Certificate Services downloads page](https://ised-isde.canada.ca/site/amateur-radio-operator-certificate-services/en/downloads).

- [Basic Qualification Question Bank for Amateur Radio Operator Certificate Examinations](https://apc-cap.ic.gc.ca/datafiles/amat_basic_quest.zip), effective July 15, 2025.
- [Advanced Qualification Question Bank for Amateur Radio Operator Certificate Examinations](https://apc-cap.ic.gc.ca/datafiles/amat_adv_quest.zip), as mirrored by HamExamTrainer on November 5, 2026.

The question and answer wording is Crown copyright, free for non-commercial study with attribution, so it is **not bundled**: the app downloads the banks from ISED (or the pinned HamExamTrainer mirror) the first time you pick a Canadian exam, via `fetch_canada.py`. The application changes the storage format and display order and preserves the English and French wording. HamExamCanZero is independent of ISED and the Government of Canada. See [ISED copyright and reproduction terms](https://ised-isde.canada.ca/site/ised/en/copyright-written-permission).

