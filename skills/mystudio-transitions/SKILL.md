---
name: mystudio-transitions
description: How to join separately generated AI video segments so the stitched film reads as one continuous piece. Use whenever a video is made of two or more segments chained by first/last frames: plan the seam in the storyboard, write HANDOFF IN / HANDOFF OUT in every segment prompt, and keep motion, light and screen direction continuous across the cut.
---

# MyStudio Transitions

Every segment is generated on its own and then butt-joined. The viewer does not see "segments"; they see one film. A seam is noticed when one of these jumps across it:

1. **Speed.** The camera or subject slows to a stop at the end of segment A (it "lands" on the end frame) and starts from rest in segment B. This stop-and-go pulse is the most common visible join. Measured on our own renders: motion drops to almost zero in the last 0.5 s of a segment, while the next one starts two to three times faster.
2. **Direction.** A pushes forward, B pans left. A camera move that changes type at the seam reads as an edit even when the frames match.
3. **Light and colour.** Exposure or white balance differs between the end of A and the start of B (we measured a 13-level luminance drop at one seam).
4. **Content.** People, props or layout change across the seam (a basket that vanishes, a face that swaps).

The fixes below are taken from editing practice (match on action, invisible cuts, whip pans, graphic matches) and from what creators report about chaining first/last-frame clips.

## Core principle: the seam is mid-motion

Cut in the middle of a movement, never after it settles. The famous bone-to-satellite cut in *2001* happens in the middle of the bone's rotation. For chained AI segments this means:

- **Segment B starts already moving.** Write "the camera continues its slow, steady push-in", not "the camera pushes in". A generation starts from a still image and will otherwise start from rest.
- **Segment A ends still moving.** The last second keeps the same speed: "through the final second the camera keeps gliding forward at the same slow, steady pace, passing the composition of the last-frame image without stopping". Never "settles", "comes to rest", "holds", "slows to a stop", "pauses" at the end of a segment that has a next segment.
- **Same move, same direction, same speed across the seam.** If A ends with a slow, steady push forward, B begins with a slow, steady push forward. Use the same speed words in both prompts; video models follow words better than numbers.
- **One camera move per segment.** Finish a move inside the segment, and change move type only at a planned transition (below), never by drifting into it.
- **Subject motion carries over too.** A walker mid-stride at the end of A is mid-stride at the start of B, in the same screen direction (keep the 180° line: left-to-right stays left-to-right).

## The two blocks every chained prompt carries

Add these blocks to each segment prompt (short: one or two sentences each) when the model takes a last-frame image and the prompt uses blocks (Seedance, Kling). For a one-paragraph prompt (Veo) use one opening sentence and one closing sentence that say the same. A model that takes the first frame only (Muse) has nothing to hand off to: its joins are cuts between photos (see below), and each segment ends on the pose after its main action.

```
HANDOFF IN
Picks up exactly where the previous segment left off: <camera move + direction + speed word, already in progress>; <subject action already in progress>.
HANDOFF OUT
Through the final second: <same camera move + direction + speed word, still moving>; <subject action still in progress>; light stays <same light phrase, direction>.
```

- First segment: HANDOFF OUT only. Last segment: HANDOFF IN only (it may end on a gentle hold, because nothing follows).
- HANDOFF OUT of segment N and HANDOFF IN of segment N+1 describe the same motion with the same words. Write them as a pair.
- The light line repeats the exact same light phrase and direction. Wording drift ("morning light" vs "soft daylight") is the biggest single cause of colour jumps.

## Choosing the transition for each seam

Choose one per seam in the storyboard. The default is the continuous move. Use the others when the location or time changes between photos.

| Seam type | Use when | How to direct it |
|---|---|---|
| **Continuous move (invisible cut)** | Same place, same moment; or the end frame of A is the start frame of B | Same camera move, direction and speed through both HANDOFF blocks. Nothing visible happens at the seam. |
| **Match on action** | A person or object is moving across the seam | A ends mid-gesture (mid-stride, hand halfway up, fabric mid-swing); B begins on the same gesture at the same phase and speed. |
| **Graphic match** | Two places share a shape or colour (a round window and the sun, a lantern and the moon) | A ends with the shape at a stated position and size in frame ("the lantern, centre-left, a third of the frame height"); B begins with the matching shape in the same position and size. |
| **Foreground wipe (occlusion)** | Location changes and something can pass close to the lens: clouds, mist, petals, a pillar, a passing body | A ends as the camera moves into or behind the element until it fills the frame; B begins with the same element filling the frame and clearing in the same direction to reveal the new place. Both halves move the same way at the same speed. |
| **Whip pan** | Energetic change of place | A ends in a fast pan with motion blur, direction stated; B begins mid-pan, same direction, same speed, and decelerates onto its subject. Use sparingly. |
| **Light bloom** | Dreamlike or spiritual change, golden-hour scenes | A ends as a light source (sun, halo, lamp) blooms until highlights fill the frame; B begins in the same bloom and resolves. Keep the colour of the bloom identical in both. |
| **Time change** | Same place, different time | Stay continuous in camera; describe the light change gradually with "as the seconds pass" inside one segment instead of across the seam. |

Do not use fades or crossfades as the creative transition; the pipeline adds a very short dissolve itself only to hide sub-frame mismatches.

## Cutting between photos: when to cut at all

A seam that opens on a new photo is a real cut. Editors judge a cut before they direct it. Rules from continuity editing:

- **Avoid the jump cut.** Two shots of the same subject from almost the same position and the same shot size read as a glitch, not an edit: the subject seems to jump. A cut between shots of the same subject needs either a camera angle change of at least 30° or a clear change of shot size (wide to medium, medium to close-up). If neither is true, do not cut: make it one continuous take.
- **Time only moves forward across a cut.** A subject that is moving must not be further back after the cut than it was before it. A boat that has travelled to the left edge must not reappear at the centre. When the next photo shows an earlier moment than where the motion ended, the segment overshot; slow the motion so the segment reaches the next photo's state in its final second.
- **Keep the eye where it was (eye trace).** The viewer's eye sits on the subject at the moment of the cut. Put the subject of the next shot near the same place in the frame, moving in the same screen direction.
- **Rhythm before cleverness.** Murch ranks emotion, story and rhythm above every technical match. A calm piece ("平静舒缓") wants few, long shots. Six cuts in twenty seconds is a montage, not a calm piece.
- **Burst photos are one shot.** Photos taken seconds apart at the same place (a burst of a boat leaving the harbour) are frames of one shot. Direct them as one continuous take that travels through what each photo shows, in order, with one camera move. Do not give each photo its own segment.

When the model can lock the last frame (Kling, Seedance, Veo), consecutive photos become start/end keyframes and the take interpolates between them. When it cannot (Muse Video 2), the pipeline merges photos of the same scene into one segment and only cuts where the place or scene changes.

## Storyboard (Chinese beats)

When writing the Chinese storyboard, describe each seam for the parent in one short line: what keeps moving across it, and which transition type is used ("镜头一直向前推，穿过飘过的云，进入下一幅画"). Describe the ending of each segment as the picture it **reaches while still moving**, not where it stops.

## End frame vs. motion

When the last-frame image pins the composition, the model tends to decelerate onto it. Ask for the composition to be **reached and passed through** with the motion still alive. If a segment is the final one of the film, a slow ease into the last frame is fine.

## Failure modes to watch for in review

- Stop-and-go pulse at a seam (A freezes, B accelerates).
- Speed mismatch (B starts much faster or slower than A ended).
- Camera move flips direction or type at the seam.
- Exposure or colour jump.
- Something changes across the seam: number of people, a held object, a face, a costume.
- Screen direction reverses (a walker goes left-to-right, then right-to-left).
- Jump cut: the next shot shows the same subject at nearly the same size and angle, so it seems to jump.
- Time runs backwards across a cut: a moving subject is further back after the cut than before it.

## Sources

- imgveo.com — How to make longer AI videos with start & end frames (motion in progress, one move per segment, prompt drift, trimming 2–3 frames at stutters).
- kenerateai.com — First and last frame AI video guide (prompt the motion not the scene, end frame derived from start frame, transition clips).
- studiobinder.com — Match cuts / types of cuts; swish (whip) pan (same direction and speed on both halves).
- Seedance 2.5 prompt-writer skill in this folder (cut types, END STATE per stage).
- Wikipedia — 30-degree rule; Jump cut; Continuity editing (match on action, screen direction).
- studiobinder.com — Walter Murch's Rule of Six (emotion, story, rhythm, eye trace, 2D plane, 3D space); eye trace.
- hackernoon.com — How to chain AI video clips without the hidden stutter at every cut (chained clips share a pixel match at the join, but motion pace still has to match).
