# AIPhotoEdit: product brief

A friendly place for family and friends with no Photoshop or AI experience to edit
their own photos. They upload a photo, say what they want, and an AI service (or
local PhotoCraft) makes the edit. Every edit is kept, so going back is always safe.

The first real job is **adding family members who couldn't attend into the
green-screen group photos**.

Decided in the interview on 2026-11-29.

## Who and how

- **Users:** family and friends, invited through an invite link in a group chat.
- **Photos are private until shared.** Only the uploader (and admins) see a photo
  and its versions until it goes into an album or gets a share link.
- **Outside services:** the provider is always shown beside the prompt, so people
  can see where a photo goes. There's no extra consent step.
- **Instances:** one server can host several groups, each a closed world with
  its own accounts, photos, people, AI keys, presets and log, under
  `instances/<id>/` in the app directory. The owner creates them and appoints
  their instance admins; the background edit, face and batch work runs in each
  instance's own database. Batches stay the owner's alone, since they read
  this machine's disk.

## Providers and keys

- **Providers:** Google Gemini, OpenAI (gpt-image), Meta Muse Image (Meta Model
  API, up to 10 photos per edit), Replicate / fal (Flux, SDXL
  inpainting, background removal), and local **PhotoCraft**
  (`/usr/local/bin/photocraft-cli`: `run`, `batch`, `serve`, `mcp`) for exact,
  non-AI steps.
- **The provider picker is always visible** next to the prompt (provider, then model).
- **Keys:** the owner adds server keys per provider and chooses who may use them.
  Each instance has its own; they are the owner's bill, so instance admins
  cannot set them.
  Anyone can add their own key for a provider, and it is used in place of the
  server's. Keys are stored encrypted like every record.
- **Allowance:** each user gets a **monthly AI-edit count** on the server's keys,
  set per user by the owner, who is the only one unlimited. Edits on a person's
  own key don't count against it.
  PhotoCraft edits are free.

## Editing

- **Branching history.** Every edit creates a new version (with its prompt,
  provider, model and inputs). Pick any version and edit from it; the other lines
  stay as branches you can go back to. Nothing is lost.
- **One result per prompt by default**, with "more like this" for up to 4
  variations shown side by side. The person keeps the ones they want.
- **Other ways to edit:**
  - **One-tap presets:** saved prompts such as "Christmas background" or "Fix
    lighting". The owner or an instance admin keeps a shared list, and anyone
    can save their own.
  - **Add a second photo** to an edit: a person to insert, or a background to use.
  - **Crop / rotate / resize**, done locally with no AI.
- Not now: painting a mask.

## Green-screen inserts (the first real job)

- The test set is 55 group shots against a green cloth. The cloth covers only the
  top of the frame; below it there is a beige wall and an outlet. Some files are
  small (965×543).
- The people to insert are separate shots against a plain white wall, not green,
  so cutting them out needs **AI background removal**, not a chroma key.
- **The goal is only to add the missing people.** The background stays as is;
  swapping it is an ordinary prompt edit if someone wants one.
- **Both methods:**
  1. **AI insert:** group photo + person photo + "add her standing at the back
     right" → Gemini/OpenAI. Most natural lighting and scale, but faces may drift.
  2. **Place and blend:** cut out the person, drag and resize them onto the photo
     (exact face), then an optional AI pass to match lighting and shadows.
- Editing is one photo at a time. Batches (below) are only for finding people
  across many photos on disk, not for editing many at once.

## Results

- Download the full-size image of any version.
- Share link: view (and download) without an account.
- Albums others in the family can browse.

## Build order (proposed)

1. **Photos and versions** (done 2026-11-29): upload (on the template's
   encrypted files, `purpose: "photo"`), a photo page at `/photos/<id>` with
   the version tree, download, and crop/rotate/flip/resize in the browser
   (Cropper.js), each saved as a new version. Code: `app/models/photos.py`,
   `app/routes/photos.py`, `static/js/photo*.js`. Known gap: HEIC photos only
   open in Safari; other browsers ask for a JPEG.
2. **Providers and keys** (done 2026-11-29): adapters for Gemini, OpenAI,
   Meta Muse, Replicate, fal and PhotoCraft (`app/providers/`, one module each, a model
   is one line); shared keys (owner) and personal keys, checked with the
   service when added, sealed with their own subkey, never shown back (last
   four only; a real key on an account that can't pay yet, such as fal's
   "user is locked", is saved anyway with the service's reason as a note);
   a monthly allowance per person on the shared keys (default 20,
   0 = none, owner unlimited, one result = one edit, failed results handed
   back); the **AI services** screen (`/ai`) and the owner's **Shared AI keys**
   screen (`/admin/ai`). `app/providers/run.py` is the one call step 3's
   edits make. Key routes are browser-session only; `ai_services` is the one
   MCP tool. PhotoCraft offers Auto tone/color/contrast, Sharpen, Black and
   white and a rough Remove background (it left the white wall in on the test
   photo, so step 4 still wants AI background removal). Gemini is proven with
   a real key (step 3); OpenAI's key checks out but has made no edit yet; fal's
   is real but the account is locked until it has a balance; the others are
   checked against each vendor's documented replies and its real "bad key"
   answer.
3. **Prompt editing** (done 2026-11-29): an **Edit with AI** card on the photo
   page (service and model pickers showing where the photo goes, whose key
   pays and the allowance left; quick-idea presets; the prompt; 1-4 results).
   An edit is a background job (`app/models/edits.py`, run by
   `app/core/edit_queue.py` on 3 worker threads, at most 3 unfinished per
   person); the page asks after it every 1.5 s and shows a live line, and
   each result becomes an `ai` version (provider, model, prompt, job) the
   moment it arrives. Results of one prompt show side by side under the photo
   with **Keep this** (deletes the others, undoable); **More like this** reruns
   the same prompt from the same version and joins them. A finished edit is
   one undo step. A server restart marks a running edit interrupted and hands
   back the allowance its missing results held; queued ones run after the
   restart. Presets (`app/models/presets.py`): a shared list the owner keeps
   (seeded with five) and each person's own, saved from the prompt box. The
   server now uses Pillow (thumbnails of AI results; photos past 2048 px or
   8 MB are sent shrunk and upright). Code: `app/routes/edits.py`,
   `app/routes/presets.py`, `static/js/photo_edit.js`. First real edits ran
   on Gemini (about 7 s a result).
   **Models stay current by themselves** (2026-11-29): nobody here should
   need to know model names, and services rename and retire them every few
   months. A daily `ai-models` job (or **Check now** on the owner's Models
   card on `/admin/ai`) asks each service with a key for its list (Gemini,
   OpenAI, Meta and fal by their model APIs, Replicate by its "image editing"
   collection), tries the newest general editors it lists (not previews,
   lite/mini cut-downs or one-job tools; fal and Replicate only among their
   15 most used) with one real edit of a small picture, takes on the ones that
   send a picture back, switches off ones the service retires or drops, and
   keeps the 4 newest on. The picker lists models newest first and defaults to
   the newest; a person's own pick lasts until a newer model arrives. An edit
   asked for on a model since switched off runs on the newest. A test is
   needed because a name proves nothing: Gemini 4 Neon/Argon/Carbon/Hydrogen
   answer in text only. Billing, key or busy failures are retried the next
   day; a model that sent no picture, after 30 days. The owner can add a
   model by id, test one, or flip a switch, and those choices stick. First
   run: OpenAI took on GPT Image 2.6 Sunburst/Flare and 2.5 Sunburst and
   dropped 1.5 and mini (retiring 2026-12-01); Gemini's default is Nano
   Banana 2.1. Code: `app/models/ai_models.py`, `static/js/ai_models.js`.
4. **Insert a person** (done 2026-11-29): the Edit with AI card has a
   **Change it / Add a person** switch. Add a person: **Choose who** (any
   version of any of your photos, or upload one on the spot), drag a box on
   the photo where they go, then **Add**: an edit with mode `insert`. The
   service gets the photo, the person and a guide copy of the photo with the
   box outlined in red (a model taking only two photos gets the box in words
   instead); `app/models/compose.py` builds both and the wording. Needs a
   model that takes 2+ photos; Flux Kontext is refused up front.
   Changed 2026-11-29: the by-hand **Place them myself** was removed (the
   button was renamed from "Let AI add them" to "Add"); **Blend in** still
   shows on `place` versions made before. Models kept swapping an existing
   person for the new one, so the insert prompt now says it is an addition,
   never a replacement, and, when faces are on, gives the headcount
   (image 1 has N people; the result must have N+1).
   Cutouts are tried best first: fal BiRefNet, then Replicate's background
   remover, then PhotoCraft's rough one; a service whose key or account is
   stuck hands over to the next. Edit jobs now carry `mode`, `inputs` and
   `box`, and AI versions record them. Code: `app/models/compose.py`,
   `static/js/photo_insert.js`. First real runs (Gemini Nano Banana 2.1):
   insert put a person inside the box with no outline left; blend kept the
   framing. Not yet tried with a real person photo against the white wall.
   Fixed on the way: providers' own `new_max_images`, `not_by_itself`,
   `complete_list` and `can_discover` were being ignored (dataclass fields
   shadowed them), so models found by the refresh were saved as taking one
   photo.
5. **Sharing:** albums, share links.
6. **Batches (local only)** -- done 2026-11-29. When the server runs on her
   own machine (not in a container), the owner can make batches: named lists
   of folders (searched with everything under them) and single image files on
   disk. A background thread (`app/core/batch_queue.py`) reads each image
   where it is (nothing is copied in), keeps a thumbnail and the faces, and
   groups the faces into people, either with the account's people ("Whole
   account") or in the batch's own pool ("Just this batch"; such a person can
   be made account-wide, or merged into an account person). Opening a person
   lists the batch's images grouped as them plus near matches, with a
   closeness slider as in FaceSorter, and the chosen ones are copied to a
   folder (numbered `001_name.jpg`) or downloaded as a zip. Rescans only look
   at new and changed files and forget deleted ones. Code:
   `app/models/batches.py`, `app/routes/batches.py`, `static/js/batches.js`.
   Faces and people now carry a `scope` ("" for the account's pool, else a
   batch id) and faces a `batch_id`.
