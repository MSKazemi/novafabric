---
section: Fixed
---
- **A large run's parsed detail is released before its answer is sent.** A worker thread could still
  hold it for a moment after the response had started; now only the serialized bytes leave the thread.
