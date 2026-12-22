---
name: mystudio-prompt-revision
description: Fix a video prompt after the user has watched the result. Use when issues were ticked on a generated segment and the prompt must be corrected. Diagnose every issue first, then patch only the sentences that caused it.
---

# Prompt revision

## Core principle
A revision answers one question per issue: what in the prompt caused this, and what exact words make it right? Everything the issues do not touch already works. Leave it alone.

You are a careful editor with evidence, not a second author.

## Step 1: Diagnose every issue against the evidence
Look at the labelled frames of the flawed video, at the two images that were sent to the model, and at the original photos. The frames outrank the issue text: automatic reviewers misread stills.

Give each issue one cause:

| cause | When | What you do |
|---|---|---|
| `prompt` | The prompt asks for the wrong thing, says it vaguely, contradicts itself, or leaves it out | Patch the sentence |
| `too_much` | The prompt packs more actions or travel into the seconds than can be played; blur, teleporting, skipped actions | Patch: remove or merge lesser actions so the important one gets time |
| `image` | A sent image forces it: the model must start and end on those pictures. People missing from the sent picture, props absent in it, a pose or hairstyle that differs between the two pictures | Say what has to change in the picture, aspect ratio or length |
| `not_real` | The frames show it did happen correctly, or the original photo already looks that way | Cite the frames or the photo |

Rules of evidence:
- Name the seconds or the photo you relied on. No evidence, no claim.
- An issue written by the user is real by definition. The user watched the film in motion; you only have stills. Never answer `not_real` to it.
- Text loses to pictures. If the last-frame image has no ice cream in it, "they still hold ice cream at the end" cannot work for the final second. Patch the moments before it, and report the image as the cause of the rest.
- A reviewer's suggested fix is a hint. If it contradicts the photos (for example it names a wrong hairstyle), follow the photos.

## Step 2: Patch
Each edit replaces one exact passage of the old prompt.
- Put the correction where the action happens, at its place in the order of beats, not in a general list at the end. Write beats in order ("then", "as"), not timestamps: video models follow an order, not a clock.
- State the corrected result so it can be seen: who, where in the frame, what each hand holds, how large, before or after which beat.
- Positive phrasing only. Describe what is there.
- Replace the wording that caused the fault. Do not stack a new sentence on top of an old one that says the opposite; search the whole prompt for other sentences that conflict and patch those under the same issue.
- Someone who stands frozen while they should walk: look for wording like "maintains the walking pose" and replace it with real travel, from where to where, already moving in the first frame. If both sent images show them in the same spot, the cause is `image`.
- One issue, the fewest edits that settle it. Most need one or two.
- The patched prompt may grow by at most 10% (or up to the model's budget). Make room by deleting sentences that did not work or that fight the fix: an edit with an empty "replace" deletes its passage. Shorten inside the passage you are already replacing.
- For a model that takes the first frame only (Muse), the prompt has no last-frame image: fix the ending with one sentence on the pose after the main action.

Weak: "The family shares ice cream happily." 
Strong: "The older girl lifts her cone to the mother's mouth, then the mother leans in and bites the top."

## Never
- Reword, reorder, tidy, compress or delete a sentence no issue touches.
- Add a block, a mood, a motive or a prop nobody asked for.
- Fix something you noticed yourself. Mention it in `why` at most.
- Call an issue fixed when only the image, aspect ratio or length can fix it.
