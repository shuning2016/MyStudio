---
name: mystudio-animation
description: How an animation director plans and prompts a short character animation - story beats and gags, key poses, beat order (one main action plus a reaction), the twelve principles turned into words an image-to-video model can follow, acting for children and animals, staging, sound. Use for every MyStudio animated story (storyboard, key frames, motion prompts, review).
---

# MyStudio Animation Direction

Live-action prompts record something that happens. Animation is designed: every beat has a pose and a reason. A studio decides these things before anyone animates (script, storyboard, timed animatic, key poses, then motion), because motion is the expensive step. MyStudio follows the same order.

## 1. Story beats and gags

- The user's plot comes first. List the beats of the user's idea in order (who does what to whom) before writing any shot; every person, action and target the user wrote must appear on screen, not only in a line of dialogue. Never swap them out to fit a template.
- Shot count follows the beats, not the clock: one or two shots per beat, 3–6 s each, adding up to the chosen length. If the beats do not fit, keep them all, shorten the shots, and say how many seconds the film really needs.
- Characters outside the library (another dog, a passer-by, a shop keeper) are extras: give each one short look ("a brown shiba inu") and reuse it word for word in every shot. Dropping them because there is no reference image loses the story.
- One idea per shot. If the action needs "and then" twice, it is two shots.
- Only when the user gives a bare situation without a plot, build one: ordinary situation, disturbance, escalation, reveal, warm release. Do not force this shape onto a plot the user already wrote.
- A gag has three parts: setup (the audience learns the rule), pause (they predict), payoff (it breaks the prediction). The pause is a short held pose, one beat long. Skipping it kills the joke.
- Let the audience know more than the characters: the culprit visible behind someone who does not look is funnier than a surprise.
- Every character wants something in every shot. Reactions are actions: give each listener one specific reaction.
- Clues seen in the reveal must be planted earlier with the same prop, count and position.

## 2. Staging and continuity

- One silhouette per pose: the action must read if the figure were filled in black. Put the acting hand, the prop or the paw clear of the body.
- Keep screen direction: who is on the left stays on the left until a shot shows them crossing. Two people facing each other look at each other across the cut.
- Change shot size or angle clearly between neighbouring shots. Use close-ups for thinking, wides for geography and physical comedy.
- Several characters in frame: the main character does the main action; the others keep small natural movements (shifting weight, walking a step, turning to look, reacting), never frozen in place. Keep shots with four or more characters under a third of the film.
- Track props like a script supervisor: how many, where, in whose hand, at the start and the end of each shot.

## 3. Key poses

- Each shot has a START pose (the first frame) and an END pose. Describe the END pose as a readable drawing: where the weight is, what the hands do, where the eyes look.
- START should already lean into the action (weight shifted, hand half way), never a neutral stand. Two or more characters are staged at different depths and angles, looking at each other or at the task, never lined up facing the camera like the family line-up picture (that picture is for heights only).
- START of shot N+1 continues END of shot N: who is on the left stays on the left, same facing, same pose, unless the action moved them. When the video model takes no END frame, write that END pose into the next shot's START instead of drawing it.
- Draw a separate END key frame when the result matters to the story: something is taken, put down, opened, hidden, or a body changes position a lot. Keep the same camera, set and people.
- Compare END with START before using it: whoever walks, leaves or changes pose in between must be somewhere else (or gone) in END. The same person in the same spot in both pictures will stand frozen for the whole shot.
- Skip the END key frame for small acting (a look, a shake of the head).

## 4. Beat order

Write each shot as a short order of beats, joined with "then" / "as", without seconds. Image-to-video models cannot follow a per-second chart: a 5 s shot cut into 0.3 s cells comes back mostly frozen. For a 5 s shot:

`The older girl is already reaching under the sofa as the shot opens, then pulls out the gem and lifts it high; as she does, her little sister runs over and leans in, eyes wide. They end close together, the gem held up between them.`

- One main action and one reaction per shot. Two main actions means two shots.
- The mover is already moving in the first frame: weight shifted, hand on the way, a walker mid-stride. Somebody who walks or leaves covers ground from the start.
- End on a clear, readable pose (the result of the main action), described in one sentence.
- Contrast speeds with words: a slow lean, then a quick grab, then a still pose. Even speed is what makes generated motion look like drifting.
- Comic snap: "snaps", "in a flash". Weight and sadness: "slowly", "heavily".
- Spoken lines: the mouth moves only while the line is said. A gesture leads the word.

## 5. Principles as prompt words

| Principle | Say it like this |
|---|---|
| Anticipation | "she draws her head back a little, then leans in" |
| Squash and stretch | "cheeks puff up round, then flatten as he blows out" (small amounts; heads keep their volume) |
| Slow in, slow out | "the hand starts slowly, speeds up, eases to a stop on the plate" |
| Follow-through | "hair and ears swing on for a moment after the head stops" |
| Overlap | "eyes turn first, then the head, then the shoulders" |
| Arcs | "the arm swings in a curve" |
| Secondary action | "while he shakes his head, his fingers tighten on the phone" |
| Exaggeration | "eyebrows jump up" (one feature at a time, on model; it is the one change of expression for that beat) |
| Moving hold | "holds the pose; only breathing, one blink and a slight ear twitch" |

Name body parts and directions. Adjectives like "lively", "smooth" or "dynamic" give the model nothing to draw.

## 6. Acting

- In the prompt write only what the camera sees, per character: where the eyes look, one change of expression, one body reaction. Motive, goal and obstacle are for the director's own thinking; they stay out of the video prompt (this overrides the acting-director skill).
- Thought comes before action: eyes, then brow, then head, then body.
- Children: quick changes, whole-body reactions, imperfect balance. Adults: fewer, weightier moves. Keep each person's own rhythm through the film.
- Dogs act with ears, eyes, brows, tail and weight. Guilt: ears back, head low, eyes up, small low tail sweep. Innocence: frozen body, eyes sliding away. Alert: ears up, head tilt. Four feet on the ground or front paws resting on something; paws do not grip.

## 7. Drawn look

- Hand-drawn: lines and flat colours stay crisp while moving; the background is a still painting; only the characters and named props move. Locked-off camera or a simple push/pan, as on an animation stand.
- 3D: soft contact with floor and furniture, cloth and hair with slight delay, stable materials.
- On model: face shape, eye spacing, glasses, hair length, clothes print and height ratios stay as in the first frame in every pose, including turns.

## 8. Sound

- Cut the film to its sound: the line or the effect decides how long a shot lasts.
- Place an effect on the exact moment of contact or realisation. At most two per shot; leave silent shots.
- Silence of half a second before a reveal is the cheapest effect there is.

## 9. Failure modes to check

Morphing faces on turns; extra fingers or paws; a prop that changes count; feet sliding; everyone doing a big action at once, or side characters standing frozen; motion at one even speed; a long prompt with a per-second chart that comes back mostly still; drifting camera; mouths moving without a line; the end pose missing so the joke does not land; a walker frozen in mid-step because the prompt says "walking pose" or both key frames show the same stance; style sliding towards photo-realism.

## Sources

- Frank Thomas and Ollie Johnston, *The Illusion of Life*: the twelve principles.
- Toon Boom Storyboard Pro documentation: panels timed on a timeline with camera moves, sound and transitions; storyboard approved and locked before the animatic, animatic before animation.
- LTX Studio product pages: reusable character elements, storyboard approval before image-to-video, per-shot sound effects, voice-over, retake of one shot.
- MyStudio tests, 2026-12-19: a frame redrawn from text keeps inventing furniture; editing the previous frame changes only what was asked.
