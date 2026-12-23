# YouTube upload add-on (optional)

You don't need this to make videos. The normal way to publish is to upload the file from `renders/` yourself. These commands are for people who want to upload from the command line using their own Google Cloud project.

> **Status:** tested only against simulated Google servers. It has not been used with a real account.

## Setup

1. In Google Cloud, enable **YouTube Data API v3** and configure the OAuth consent screen. While the app is in Testing mode, add your account as a test user; Google then expires the connection after 7 days.
2. Create an OAuth client of type **Desktop app** and save the file as `~/.config/beyond-the-unknown-studio/youtube/client_secret.json`.
3. Run `studio youtube connect`, choose the exact channel, and grant every permission.

Credentials are stored outside the repository, readable only by you. `studio youtube disconnect` removes them.

## Uploading

```bash
studio youtube prepare <project-id> --title "..." --description "..." --tag History
studio youtube approve <project-id>
studio youtube upload <project-id>
studio youtube verify <project-id>
```

Uploads are private. The approval covers one exact video, its metadata, and one channel, so connect before approving. Changing any of them requires a new approval.

If an upload is interrupted, run `upload` again to continue it. If the Studio can't tell whether the video arrived, it stops: check YouTube Studio before doing anything else.

A custom thumbnail is applied with `studio youtube thumbnail <project-id>` once YouTube finishes processing. Making a video public, unlisted, or scheduled needs a separate approval; see `studio youtube approve --help`.

## Good to know (checked December 2026)

- Google no longer forces uploads from unverified apps to be private. The Studio's own approvals are what keep a video from going public.
- The default limit is 100 uploads per day.
- If a video contains realistic altered or synthetic content, declare that in YouTube Studio. This add-on doesn't send the declaration.
- Google requires apps offered to other people to have a privacy policy. The Studio doesn't include one.
