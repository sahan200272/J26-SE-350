# Component 1: pending evaluation requirements

Evaluation steps that cannot run yet because they wait on a recording, a decision or other hardware. Development goes on without them (decided by Nisal on 2026-12-20). They must be completed before the final evaluation chapter is written. When an item is done, tick it and add the date and the output file.

## Recordings postponed by Nisal (2026-12-20)

- [x] **R1. Live phone session with the watchdog running.** Done 2026-12-23: 5 live sessions, 19 chunks, p50 5.7 s and p95 8.5 s from end of chunk to transcript. Output: `c1_outputs\phone_test`; report: `test_output/PHONE_live_report.md` (git-ignored).
  - **Why:**
    - Every latency measured so far comes from *replayed* sessions.
    - The live phone→transcript latency (FR12) needs the phone and the PC running at the same time.
    - It also needs the phone/PC clock offset to be measured.
  - **How:**
    1. Start the watchdog on the PC:

       ```powershell
       python -m hub_speech_pipeline.watchdog --structured --ner gliner --serial <adb-serial>
       ```

       `--serial` makes it measure the clock offset over adb.
    2. Record a normal session on the phone.
    3. Wait until it has been delivered and processed.
  - **Then:**
    1. Run `python -m hub_speech_pipeline.eval.m5_latency` on the outputs. Chunks whose `latency.clock_corrected` is true are counted as live latency, and the tool reports p50/p90/p95.
    2. Run `tools/check_c2_inbox.py` to confirm that the session reached C2.
  - **Gives:** end-to-end and per-stage live latency, together with the uncertainty of the clock offset.

- [x] **R2. Solo session of 10 minutes or more.** Done 2026-12-23 (scripted reading, session `20261223T113521_3dbd`): 75 of 75 chunks, 1 speaker, session RTF 1.42 on CPU, PC process peak 3.4 GB. Report: `test_output/PHONE_live_report.md` (git-ignored).
  - **Why:**
    - All 23 of Nisal's own sessions are short.
    - A long session tests three things:
      - session-level RTF and peak RAM, when diarization runs over the whole session;
      - whether the speaker label stays stable across many chunks (one speaker should get one label);
      - whether the chunking produces any lost or duplicated segments (NFR7).
  - **How:** one person speaks naturally for 10 minutes or more in a quiet room, using the normal app flow.
  - **Then:**
    - Process it with the watchdog (live or replay).
    - Check the number of speakers found (it should be 1).
    - Check the RTF and resources fields in the record.
    - Check the manifest against the processed chunks.

- [ ] **R3. Internet-off session (NFR4, FR5).** Postponed by Nisal on 2026-12-24 until the router's internet can be turned off.
  - **Why:** shows that capture, LAN transfer, processing and delivery all work with no internet connection.
  - **How:** turn off the router's internet but keep its Wi-Fi on (the phone and PC still need the LAN), and turn off the phone's mobile data. `Test-NetConnection 8.8.8.8 -InformationLevel Quiet` must print `False`. Then record one short session with the watchdog running.
  - **Then:** check that every chunk arrived, the record reached the C2 inbox, and `network_attempts_blocked` in `run_*.json` is empty.

## Waiting on other inputs

- [ ] **Silero VAD on the phone (M6).** The package was approved (2026-12-20) and the experimental implementation is in place. The phone run is still to do.
  - **Build the Silero version:**

    ```powershell
    flutter build apk --release --dart-define=C1_VAD=silero
    ```

    Use a debug build (`flutter run --dart-define=C1_VAD=silero`) to see the log.
  - **Timing in the log:** at the end of each session the log shows a `[vad] silero timing {...}` line, with per-frame time p50/p95/max in µs, the largest queue depth and the number of failures.
  - **Measure on the Galaxy A06**, for both Silero and EnergyVad:
    - per-frame VAD time (p50, p95 and max against the 32 ms frame budget);
    - app CPU and memory while recording;
    - APK size increase;
    - battery use over a 10-minute recording. This can be combined with R2.
  - **Check the port** against the PC reference (`vad/silero.py`) frame by frame on the same WAV.

- [ ] **Entity gold labels.**
  - Nisal labels the 23 templates in `05 - Datasets and Audio\C1_own_recordings_gold\`; the rules are in that folder's `README.md`.
  - Then run `python -m hub_speech_pipeline.eval.m5_entities score`, which reports per-type P/R/F1 for rules, GLiNER and the hybrid, on gold text and on ASR text.
- [ ] **Remaining 12 AMI test meetings** (EN2002, IS1009, TS3003, parts a–d) on the GPU laptop.
  - Use the same `eval.m5_speakers both` command with `--device cuda`.
  - Also gives the GPU utilisation, VRAM and latency figures that Nisal asked for.
- [ ] **Multi-speaker recordings with teammates.** These wait on an answer about ethics approval. Do not collect them before approval is confirmed.
- [ ] **C1→C2 contract sign-off** with Munasingha. After that, the schema is copied to `shared/schemas/`.
