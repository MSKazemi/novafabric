# Annex IV files made by earlier releases

Written by the code of v0.57.0 and v0.122.0 from the golden capsule
`tests/fixtures/golden-capsule/v0.109.0-evidence-lab/corrected`, with
`nova export-annex-iv --deployment-id dep-example` and
`nova safety-case build --template eu-ai-act-annex-iv-v0`.

They call elements 10 to 15 points of Annex IV, which has nine. That wording was corrected
later; these files keep it on purpose, as users have such files. Do not regenerate or edit
them: `tests/compliance/export/test_annex_iv_files_of_earlier_releases.py` checks that they
still read and verify.
