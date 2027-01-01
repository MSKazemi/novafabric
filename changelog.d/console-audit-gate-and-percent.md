---
section: Fixed
---

- **The console compliance audit no longer colours its score green on the score alone**
  (experimental). It coloured the score green from 80% up whatever else was wrong, so a run whose
  seal does not verify could show a green 100%. It now lists the findings, and a profile with no
  captured evidence reads "not scored" instead of 0%. This panel shows no gate verdict yet, so its
  score is amber or red; the Audit Coverage panel shows the gate.
- Console scores no longer round up to 100%: 199 of 200 protected fields now reads as 99%, in the
  redaction X-ray, the compliance audit score and the per-control coverage scores, the NIST AI RMF
  export, the trust radar and replay similarity.
