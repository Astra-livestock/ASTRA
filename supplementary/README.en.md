[Русский](README.md) · **English**

# Supplementary materials S1–S9

Raw outputs of the computer-vision evaluation for the article *ASTRA: Verification-Gated Camera Counting for Traceable Small-Ruminant Inventory Records*. The tables and figures of the article are built from them. The archives are published in the [supplementary-s1-s9](https://github.com/Astra-livestock/ASTRA/releases/tag/supplementary-s1-s9) release rather than in the source tree, so that cloning the repository stays light.

| File | Content | In the article | Size |
|---|---|---|---|
| [S1](https://github.com/Astra-livestock/ASTRA/releases/download/supplementary-s1-s9/ASTRA_S1_evaluation_icaerus_clip13.zip) | Evaluation on ICAERUS clip 13, fine-tuned and pretrained YOLO11: weights hashes, dataset fingerprint, parameters, hardware; per-frame counts; metrics; paired comparison | Tables 2 and 4, Figures 4 and 6 | 926 KB |
| [S2](https://github.com/Astra-livestock/ASTRA/releases/download/supplementary-s1-s9/ASTRA_S2_evaluation_auth_sheep.zip) | The same on 200 AUTH-Sheep frames | Table 7, Figure 6 | 445 KB |
| [S3](https://github.com/Astra-livestock/ASTRA/releases/download/supplementary-s1-s9/ASTRA_S3_production_session_clip13.zip) | Record of the production counting session: parameters, count purpose, candidate tallies, 46 events with frame and video time, review decision, action log | Figure 3 | 4 KB |
| [S4](https://github.com/Astra-livestock/ASTRA/releases/download/supplementary-s1-s9/ASTRA_S4_models.zip) | Model export and training records: hashes, training curves, arguments, devices | Section 2.6 | 11 KB |
| [S5](https://github.com/Astra-livestock/ASTRA/releases/download/supplementary-s1-s9/ASTRA_S5_test_report.zip) | Test report: JUnit XML, coverage XML, console output (2,729 passed, 8 skipped, 100% line coverage) | Table 1, Section 3.1 | 129 KB |
| [S6](https://github.com/Astra-livestock/ASTRA/releases/download/supplementary-s1-s9/ASTRA_S6_lovo.zip) | Leave-one-video-out validation: evaluation archives of folds 8, 10 and 12 (fold 13 is S1), training records, splits, summary | Table 5 | 2.8 MB |
| [S7](https://github.com/Astra-livestock/ASTRA/releases/download/supplementary-s1-s9/ASTRA_S7_ablations.zip) | Ablations on cached detections: frame step, ByteTrack, undercount signal per session and per frame; detection cache | Tables 6 and 8 | 379 KB |
| [S8](https://github.com/Astra-livestock/ASTRA/releases/download/supplementary-s1-s9/ASTRA_S8_generations.zip) | Comparison of 15 models of five YOLO generations: 60 training runs, evaluations on the test clips and external datasets, passage, latency, fixed-threshold test of the undercount warning | Tables 9–11, Figure 7 | 38.3 MB |
| [S9](https://github.com/Astra-livestock/ASTRA/releases/download/supplementary-s1-s9/ASTRA_S9_data_provenance.zip) | Data provenance: passage references for all ICAERUS clips, splits, AUTH-Sheep sampling reports with frame numbers and seed, checksums of all downloaded files | Section 2.6 | 6 KB |

## How they were produced

The files were produced by the code in this repository: the `scripts/experiment_*.py` scripts and the `cv_evaluate` command. The run order and parameters are in [docs/en/CV.md](../docs/en/CV.md), Section 4.5. Training ran on a GPU; inference and metrics on a CPU. Local paths in the files were replaced with `<repo>`.

## Not included

- **Datasets.** They are openly available on Zenodo under CC BY 4.0: ICAERUS (10.5281/zenodo.12094356, 10.5281/zenodo.18889623, 10.5281/zenodo.14929694) and AUTH-Sheep (10.5281/zenodo.13843376). The checksums of the downloaded files are recorded in S9.
- **Fine-tuned model weights.** They are derived from Ultralytics weights and fall under AGPL-3.0, so they are not included; their SHA-256 hashes are in S4 and S8.

## SHA-256 checksums

```
8f39041c1b19617040f6ad0b6bd9a396c6e5c667a5825034904882aabbe5557b  ASTRA_S1_evaluation_icaerus_clip13.zip
ddae3d70c4790bc1af635f49709376225a450c9eac5ee9c4698ebad0a3a3cc6d  ASTRA_S2_evaluation_auth_sheep.zip
994be55c54be82d64ac7fd1366353acc8ba57ad4bec99a7d41f0fc2419502dbd  ASTRA_S3_production_session_clip13.zip
a6a997066860e84c13f6121a121e731532f5feaeb97a9527390082b4b1117ab7  ASTRA_S4_models.zip
7f31b8b30e33df4275b0b2d3d3df3cbce5f7644116570e41f45fc4ccda7c026b  ASTRA_S5_test_report.zip
b0baa204a3b5f1c84ee774b5d4730c6d2de98b77f413abc1862f55ba4391fbd2  ASTRA_S6_lovo.zip
1a9115b9bf905738daca5b9c0477ddb87547c75b04678f0057d44df2246818fd  ASTRA_S7_ablations.zip
e2a46d2df0e04d39add61b882dde4613721da287c5f7c56207fdd3ade5f97c63  ASTRA_S8_generations.zip
422c452153b2507d3f9e31fd4ba6db3090e434a20470d4700f9b0f91d042c7c0  ASTRA_S9_data_provenance.zip
```

The same checksums are in the [SHA256SUMS](SHA256SUMS) file. To verify the archives, download them into one folder together with that file and run:

```bash
sha256sum -c SHA256SUMS
```
