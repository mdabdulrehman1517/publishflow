# Audio for posts

For the people who prepare posts, and for the administrator who sets the limits. The controls are in the **Audio**
section of the post editor. They work on the saved post, so save the media first.

## Add your own music

1. Open a post with one video or one image.
2. Choose **Upload music** and pick an MP3, WAV or M4A file (up to 30 MB and 10 minutes).
3. Say why the company may use it and confirm the rights. The confirmation is stored with your name and the time.
4. Select the track in **Music library**. Set start, end, fades and volume. For a video you can also lower or mute the
   original sound.
5. Choose **Create preview**. The video is made in the background.
6. Play the preview, then choose **Use this version**. Until then the post does not change.

**Use original audio** goes back to the uploaded file, which is always kept. The published video contains the same sound
as the preview.

**An image with music becomes a Reel.** Instagram image posts cannot carry an uploaded sound. PublishFlow asks first,
then makes a vertical 1080 × 1920 video of 3 to 90 seconds.

Carousels keep the sound of their videos; music cannot be added to them.

If the post is approved, a change of audio asks for a new approval. While a preview is being made, the post cannot be
scheduled.

### Rights

Only upload music that the company owns or has licensed for commercial use on social media. A personal streaming account
is not a licence. Instagram can still mute or remove a post when a rights holder objects. PublishFlow does not
download music from Instagram and cannot check a licence.

## Instagram's own audio

Off by default. It uses Meta's audio search for professional accounts and works on **Reels only**. It has not been
verified with a real account.

To try it, an administrator sets `INSTAGRAM_NATIVE_AUDIO_ENABLED=true` on a live server and connects the account again.
Otherwise the **Instagram audio** tab explains why it is not available. Search results always come from Instagram.

- The available catalogue depends on the account and the country. Business accounts usually see less music.
- You can set the volumes but not trim the audio.
- Instagram adds the sound when the Reel is published, so PublishFlow cannot show a finished preview.

## For the administrator

| Setting | Default |
|---|---|
| `AUDIO_MAX_BYTES` | 31457280 (30 MB) |
| `AUDIO_MAX_DURATION_SECONDS` | 600 |
| `AUDIO_RENDER_TIMEOUT_SECONDS` | 300 |

FFmpeg runs in the media worker without network access, with limits on time, memory and file size. The picture of a video
is copied without a new encoding. Values from the form reach FFmpeg only as checked numbers, never as shell text.
