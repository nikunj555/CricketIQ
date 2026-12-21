# Media Licenses & Sources

CricketIQ does **not** bundle copyrighted broadcast cricket footage or claim player endorsements.

| Asset Category | Source / License | Notes |
|---|---|---|
| Shot learning links (`backend/app/data/shot_videos.json`) | External links to [Sikana Cricket](https://www.sikana.tv/en/sport/cricket/) | Linked out only (no embedding, no hotlinking, no downloaded video files). Related matches carry a `"Similar technique"` label. |
| Reference technique profiles (`backend/app/data/reference_catalogue.py`) | Coaching manual biomechanical ranges | Neutral attribution: `"Reference technique (coaching manual ranges)"`. |
| Test fixtures (`backend/tests/fixtures/*.mp4`) | Local project sample/test clips | Used strictly for automated regression testing. |
| User uploads (`storage/uploads`, `storage/annotated`, `storage/thumbnails`) | User-provided at runtime | Ignored by `.gitignore` and `.dockerignore`; auto-swept after `MEDIA_RETENTION_HOURS` (default `24 h`). |
| Model weights (`backend/app/models/assets/`) | MediaPipe `.task` files (Apache 2.0) & project-trained `phase_bilstm.npz` | BiLSTM benchmark trained on synthetic sequences only. |
