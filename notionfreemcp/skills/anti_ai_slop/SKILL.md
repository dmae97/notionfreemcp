---
name: notionfreemcp-anti-ai-slop
description: Bilingual (Korean and English) anti-AI-slop skill embedded in notionfreemcp for daily work reports, technical summaries, and Notion pages.
license: MIT
metadata:
  version: "1.0.0"
---

# Embedded anti-AI-slop skill for Notion reports

This skill defines the writing and verification rules bundled with `notionfreemcp` version `1.0.0`. Apply it whenever drafting, reviewing, or publishing daily work reports and technical pages in Korean or English.

## Prime directives

1. Keep facts exact. Preserve numbers, dates, commit SHAs, file paths, command names, URLs, and inline code spans verbatim.
2. Keep the author's register. Do not convert Korean endings among `~함`, `~다`, and `~습니다` during cleanup. Report mixed registers as advisory output instead.
3. Attach evidence to every claim of progress. Pair change words with a count, latency, commit SHA, test result, or file name on the same line.
4. Do not invent missing metrics or causes. State what the log or diff does not show.
5. Keep code blocks, inline code, URLs, and quoted source text untouched during cleanup.

## Korean report tells

Severity levels map to S1 (high, blocks gate), S2 (medium, deducts score), and S3 (advisory info, zero penalty).

- S1 high patterns include connective-free double passive (`되어지다`, `어지게 된다`), translationese (`~에 있어(서)`), symmetric antithesis (`A인가, B인가`), report cliches (`본 보고서에서는`, `알아보고자 한다`, `시사하는 바가 크다`, `주목할 만하다`, `괄목할 만한`, `교훈을 얻었다`), throat-clearing openers (`이번 작업에서는`, `결론부터 말씀드리면`, `주목할 점은`, `핵심은 바로`), binary contrasts (`단순한 X가 아니라`, `뿐만 아니라`), AI hype words (`획기적`, `혁신적`, `시너지`, `패러다임`, `극대화`, `도모`, `제고`, `원활`, `완벽`, `매끄럽게`, `폭넓은`, `선도적`, `탁월한`, `유기적`, `긴밀히`, `다각적`), chatbot closings, decorative emojis, decorative stars (`★`, `☆`), em dashes (`—`), spaced double hyphens (` -- `), and bold label colons on list items.
- S2 medium patterns include connective-ending commas (`-면서,`, `-으며,`, `-는데,`, `-지만,`, `-아서,`, `-어서,`), particle spacing after ASCII or code tokens (`API 에서`), translationese (`~을 통하여`), cleft frames (`중요한 것은`, `필요한 것은`, `문제는 바로`, `핵심은 바로`), generative metaphors (`청사진`, `적신호`, `경고등`, `신호탄`, `잠식하`, `짓누르`, `초석을 다지`, `발판을 마련`, `토대를 마련`, `지평을 열`), spaced middot lists (`A · B · C` while keeping compound middots like `성능·품질`), curly quotes, filler adverbs (`매우`, `정말`, `상당히`, `대단히`, `굉장히`, `사실상`, `근본적으로`, `본질적으로`, `실질적으로`, `단순히`), exclamation marks, mid-sentence colons, ungrounded progress claims, document-level opinion-ending density (`~라고 생각한다` 3 or more times and at least 1 per 1000 Korean characters), and paragraph-leading connector ratio (3 or more paragraphs and at least 25%).
- S3 advisory info warns when formal `~합니다`/`~습니다` endings and plain `~한다`/`~했다`/`~이다` endings both appear at least 2 times in prose.

## English report tells

- S1 high patterns include throat-clearing openers (`here's the thing`, `it's worth noting`, `it is important to note`, `needless to say`), AI vocabulary (`delve`, `crucial`, `pivotal`, `showcase`, `testament`, `underscore`, `vibrant`, `tapestry`, `intricate`, `garner`, `interplay`, `fostering`, `enduring`, `enhance`, `landscape`, `seamless`, `robust`, `leverage`, `utilize`), superficial participle tails (`, highlighting`, `, reflecting`, `, underscoring`, `, showcasing`, `, fostering`), significance inflation (`stands as a testament`, `marks a turning point`, `plays a crucial role`, `sets the stage for`), signposting (`let's dive`, `let's explore`, `without further ado`, `in this report we will`), generic endings (`the future looks bright`, `exciting times lie ahead`, `step in the right direction`), binary contrasts (`not just X but Y`), chatbot phrases, em dashes, spaced double hyphens, decorative emojis, decorative stars, and bold label colons.
- S2 medium patterns include vague attribution (`experts argue`, `industry reports`, `studies suggest`, `it is widely believed`), jargon metaphors (`game-changer`, `cutting-edge`, `world-class`, `state-of-the-art`, `mission-critical`, `bleeding-edge`, `best-in-class`, `north star`, `flywheel`, `paradigm shift`), fancy copulas (`serves as`, `stands as`, `boasts`), filler adverbs (`really`, `just`, `literally`, `genuinely`, `honestly`, `simply`, `actually`, `deeply`, `truly`, `fundamentally`, `inherently`, `inevitably`, `interestingly`, `importantly`, `crucially`, `in order to`), title-case headings of 4 or more English words, curly quotes, exclamation marks, mid-sentence colons, and ungrounded progress claims.

## Scoring rubric and grades

Each report receives a 0 to 50 total across 5 dimensions (0 to 10 points each).

| Dimension | Focus |
| --- | --- |
| `directness` | Facts appear immediately without throat-clearing, signposting, or binary contrast frames. |
| `rhythm` | Sentence lengths vary without metronomic runs, em dashes, connective commas, or title-case headings. |
| `trust` | Claims carry concrete evidence with no vague attribution, chatbot text, or generic endings. |
| `authenticity` | Plain concrete words replace AI vocabulary, double passives, metaphors, and decorative glyphs. |
| `density` | Filler adverbs, wordy translationese, and connector-heavy paragraph openings are removed. |

| Grade | Threshold |
| --- | --- |
| `A` | Total at least 45 and `high_count == 0` |
| `B` | Total 40 to 44 and `high_count == 0` |
| `C` | Total 35 to 39 and `high_count == 0` |
| `D` | Total below 35 or `high_count > 0` |

## Four-axis preservation gate

Every automatic cleanup pass checks 4 preservation axes before accepting rewritten text.

1. Fact retention checks multisets of inline code spans, URLs, and prose numbers. Missing tokens or newly invented prose numbers trigger `abort`.
2. Change-rate ceiling measures normalized edit distance on prose. For prose of at least 200 characters, change rate above `0.30` triggers `warn` and `0.50` or higher triggers `abort`.
3. Modality retention counts Korean and English obligation and hedging markers (`해야 한다`, `필요하다`, `수 있다`, `must`, `should`, `may`, `might`, `could`). Drops trigger `warn`.
4. Zero reverse-injection checks that cleanup never increases connective-ending commas or filler kickers (`결국`, `하는 이유다`, `더 이상`). Any increase triggers `abort`.

## Report workflow

1. Gather facts from Git history, test output, or command logs before writing.
2. Draft short declarative sentences in one consistent register, pairing every claim with a count, path, SHA, or command result.
3. Run `notionfreemcp antislop --file report.md --min-score 40` or call `notion_check_antislop`.
4. Revise every flagged line manually when a deterministic fix does not apply, keeping all facts intact.
5. Publish with `notion_write_journal`, `notionfreemcp journal`, or `notion_create_page` and `notion_sync_page` using `antislop_mode="enforce"`.

Example audit footer in Korean.

```markdown
내장 anti-AI-slop 스킬(1.0.0) 검사 결과 50/50점(등급 A, 고위험 위반 0건)으로 통과했다.
```

Example audit footer in English.

```markdown
Embedded anti-AI-slop skill (1.0.0) check passed at 50/50 (grade A, 0 high violations).
```
