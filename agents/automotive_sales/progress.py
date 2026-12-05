"""Where an ad is on its way to Marketplace, for the progress bar in the car app. Pure: reads nothing, writes nothing.

Steps: 1 Ad written, 2 Your approval, 3 Video, 4 Dropbox (the Muse inbox), 5 Live.
`stage` is the short name shown in bold (e.g. "Approved · Making video"); `label` is the one-line detail.
`state` is "active" (working on it), "waiting" (on you or on Muse), "held" (you must fix something),
"error" (stopped) or "done".
"""

STEPS = ["Ad written", "Your approval", "Video", "Dropbox", "Live"]
POSTING_ERRORS = {"blocked": "Facebook showed a block or warning.", "failed": "Posting failed.",
                  "duplicate_flagged": "Facebook flagged a duplicate."}


def _bar(step: int, state: str, stage: str, label: str) -> dict:
    return {"steps": STEPS, "step": step, "state": state, "stage": stage, "label": label}


def posted_at(entry: dict) -> str | None:
    """When the ad first went up on Facebook (UTC ISO time), from the posting log's status history."""
    return next((h.get("at") for h in entry.get("history") or [] if h.get("status") in ("live", "posted_myself")), None)


def progress(status: str, video: dict | None = None, posting: dict | None = None,
             held: list[str] | None = None, inbox_on: bool = True, queue_place: int | None = None) -> dict:
    """status: the draft's status. video: its video.json (or None). posting: its PostingLog entry (or None).
    held: what stops an approved ad from going to Dropbox (handoff checks), empty when nothing does.
    queue_place: 1 for the car Muse posts next, 2 for the one after it, and so on (None when unknown)."""
    video_status = (video or {}).get("status")
    if status == "processing":
        return _bar(1, "active", "Generating the ad", "Reading the screenshot and writing the ad…")
    if status == "error":
        return _bar(1, "error", "Generation failed", "The ad could not be made. Start a new ad.")
    if status == "rejected":
        return _bar(2, "error", "Rejected", "Rejected.")
    if status != "approved":
        if video_status == "making":
            return _bar(2, "waiting", "Draft · Making video", "Waiting for your approval. The video is being made meanwhile.")
        return _bar(2, "waiting", "Draft · Needs your approval", "Waiting for your approval.")

    entry = posting or {}
    posted = entry.get("status")
    if posted in ("live", "posted_myself", "removed"):
        bar = (_bar(5, "done", "Live on Marketplace", "Live on Marketplace.") if posted == "live" else
               _bar(5, "done", "Posted by you", "Posted by you.") if posted == "posted_myself" else
               _bar(5, "done", "Removed", "Removed from Marketplace."))
        bar["posted_at"] = posted_at(entry)
        return bar
    if posted in POSTING_ERRORS:
        return _bar(4, "error", "Posting problem", POSTING_ERRORS[posted])
    if posted == "sent":
        if entry.get("result_note"):
            return _bar(4, "held", "Muse could not post", f"Muse could not post it: {entry['result_note'][:200]}")
        if queue_place == 1:
            return _bar(4, "waiting", "Uploaded to Dropbox · Next for Muse", "In Dropbox. Muse posts this one next.")
        if queue_place:
            return _bar(4, "waiting", f"Uploaded to Dropbox · #{queue_place} in line",
                        f"In Dropbox. Muse posts it after the {queue_place - 1} "
                        f"car{'s' if queue_place > 2 else ''} ahead of it.")
        return _bar(4, "waiting", "Uploaded to Dropbox · Waiting for Muse", "In Dropbox. Waiting for Muse to post it.")

    if video_status == "making":
        return _bar(3, "active", "Approved · Making video", "Making the video…")
    if held:
        return _bar(3, "held", "Approved · Held", "Held from Dropbox: " + " ".join(held))
    if not inbox_on:
        return _bar(3, "done", "Approved · Post it yourself", "Approved. Ready for you to post.")
    if video_status == "error":
        return _bar(3, "error", "Approved · Video failed",
                    "The video failed; the ad goes to Dropbox without it. Re-make it in Videos.")
    done = "Video done. " if video_status in ("ready", "check") else ""
    return _bar(3, "done", "Approved · Uploading to Dropbox",
                done + "Queued for Dropbox (checked every minute, oldest car first).")
