---
section: Changed
---

- **The live topology page no longer downloads the 3D code until you open the 3D view.** Three.js was
  part of the page's one script, so every visit loaded it. It is now a file of its own: the
  script of the first load goes from 558 kB to 237 kB (gzip). While the 3D code loads the view says
  so; when it cannot be loaded the view gives the reason and a **Retry**, and the other views
  stay usable.
