---
name: mystudio-cinematography
description: How a director of photography designs the shots of a short family film so it reads as cinema, not a phone clip. Use for every MyStudio storyboard and segment prompt - shot size progression, one motivated camera move per shot, a fixed lens (no zoom), composition with depth, and holding the camera steady enough to feel deliberate.
---

# MyStudio Cinematography

A phone clip and a film shot of the same place differ in a handful of decisions, not in resolution. Every segment prompt makes these decisions explicitly; the model will otherwise make the phone's choices (centre framing, wide lens, aimless drift, zoom).

## 1. Shot sizes tell the story

Plan the film as a sequence of shot sizes, not a list of places.

| Shot | Job | Typical lens (full-frame equivalent) |
|---|---|---|
| Extreme wide / establishing | Where are we, what time of day | 24–35 mm, or 85–135 mm when compressing a distant landmark (a mountain behind a harbour) |
| Wide | The subject in its place | 35 mm |
| Medium | The subject doing its action | 50 mm |
| Close / detail | Texture, a hand, a face, the wake behind a boat | 85–100 mm |

- Open wide, move closer as the action matters more, and end on a wide that lets the viewer breathe. Two consecutive shots of the same size read as a jump (see mystudio-transitions).
- When a segment starts from a photo, the photo sets its shot size. Use the camera move inside the segment to change size (a slow dolly-in from wide to medium), not a zoom.

## 2. One motivated move per shot

- Each segment has exactly one camera behaviour: locked-off, slow dolly in/out, lateral track, pan, tilt, or crane/pedestal. Name it once, with its direction and a plain speed word (slow, steady, gentle, brisk), and keep it for the whole segment. Video models follow speed words better than numbers.
- The move has a reason: follow the subject (track at the boat's speed, keep it on the same third of the frame), reveal something (tilt up from the water to the mountain), or bring the viewer closer to a feeling (slow push-in on a face).
- Calm pieces move slowly: "a slow, steady dolly", "a gentle pan". Fast moves are for energy and are the exception.
- A locked-off shot with movement inside the frame (waves, a boat crossing) is cinema too. Use it.

## 3. Lens: keep it fixed

- Move the camera physically (dolly) instead of zooming; a zoom flattens space and looks like a phone. Naming a focal length in mm is optional ("on a long 85 mm lens"); when you name one, keep it for the whole shot and say so positively ("the lens stays fixed"). Shot size in words matters more than the number.
- Long lenses (85–135 mm) compress distance: a far mountain looms over the harbour. Wide lenses (24–35 mm) exaggerate depth for foreground interest.
- Depth of field follows the lens and the scene: distant landscapes stay sharp; close people get a softer background.

## 4. Composition with depth

- Rule of thirds: horizon on the upper or lower third line, never across the middle. The subject sits on a third, with lead room in the direction it moves or looks.
- Three layers: foreground (rail, rocks, branches, water texture), midground (the subject), background (mountain, skyline). A foreground element moving past the lens gives parallax, which makes the image feel shot rather than generated.
- Keep the key subject whole in frame for the whole segment: the summit, every head, the boat. If the move would push it out, the move is wrong.
- The final film is often cropped to 2.39:1 widescreen in finishing: keep the important action in the middle 60% of the frame height and give the sky or ground around it some room.

## 5. Light and colour continuity

- Keep the light the photos show (direction, time of day, warmth). Keep a midday photo at midday; the grade will warm it gently.
- Describe the light in words ("warm late-afternoon sun from the left") and repeat the same phrase in every segment; models read words, not colour temperatures.

## 6. Pace

- Let shots run long enough to read: at least 3–4 seconds for wides, 2–3 for details.
- Begin each shot with the action already happening and end it before the action fully resolves; the cut carries the energy forward.

## Words that do not help

"Cinematic", "epic", "masterpiece", "8K", "ultra-detailed" add nothing to a video model. Replace them with the concrete decisions above: shot size, one move and its speed word, where the subject sits in frame, what is in the foreground.

## Sources

- StudioBinder: shot sizes, camera movement types, lens focal length and compression, rule of thirds and lead room.
- Walter Murch, *In the Blink of an Eye*: rhythm and eye trace as reasons for a cut.
- MyStudio renders, 2026-12-19: unpinned lens drifted into a zoom (Fuji harbour, Muse); phone-like centre framing; widescreen crop and grade verified on the same footage.
