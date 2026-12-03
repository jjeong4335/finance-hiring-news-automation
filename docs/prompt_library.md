# Prompt Library

Copy-paste prompts for the Claude app. No code needed. Each one asks Claude to stay inside the source text and to flag uncertainty, because every output here is checked by a person before it goes into Invenias or a client document.

Tip: save these as Project instructions in Claude so the whole team uses the same version.

---

## 1. People moves from a newsletter → table

```
Below is a financial industry newsletter. Extract every personnel move into a table with
these columns:
Name | Previous firm | Previous title | New firm | New title | Desk/team | Move type | Location | Evidence

Rules:
- Use only what the text says. Leave a cell blank if it is not stated. Do not guess.
- Move type is one of: new hire, departure, promotion, internal move, retirement, other.
- Evidence is a short exact quote from the text supporting the row.
- If a move is rumored, interim, planned or unclear, add "CHECK:" and the reason in the
  Evidence column.
- If there are no moves, say "No personnel moves found."

<newsletter>
[paste here]
</newsletter>
```

## 2. Candidate bio draft

```
Write a 3-sentence professional bio for [NAME] using ONLY the notes below.
Do not add schools, years of experience, deal names or achievements that are not in the notes.
After the bio, list anything a recruiter would normally want that is missing from the notes.

<notes>
[paste research notes, approved records or public announcement]
</notes>
```

## 3. Desk and team map for one firm

```
From the sources below, build a map of [FIRM]'s teams.
For each desk or team: list the people named, their title, and the source line.
Mark who joined, who left, and who was promoted, with dates if stated.
Put anyone whose team is not stated under "Team not stated". Do not infer teams from titles.

<sources>
[paste announcements, notes, filings]
</sources>
```

## 4. Boolean search string

```
Write a Boolean search string for LinkedIn Recruiter to find:
- Role: [e.g. portfolio manager, credit]
- Current or past firms: [list]
- Exclude: [e.g. analysts, interns, sell-side research]
- Location: [city]
Give the string, then explain each part in one line so I can adjust it.
Use quotes for exact titles and parentheses for OR groups.
```

## 5. Second-pass check of AI output

```
Here is a source text and a table someone extracted from it.
For every row and cell, check whether the source supports it.
Return only the problems: row, field, what the table says, what the source says
(quote it), and whether it is wrong, unsupported, or missing.
If everything is supported, say so.

<source>
[paste]
</source>
<table>
[paste]
</table>
```

## 6. Officer changes in an SEC 8-K (Item 5.02)

```
This is an SEC Form 8-K. Find any departure or appointment of directors or officers
(usually Item 5.02). For each: name, role, effective date, whether it is an appointment,
resignation, retirement or termination, and the exact sentence it comes from.
Ignore compensation details unless I ask.

<filing>
[paste]
</filing>
```
