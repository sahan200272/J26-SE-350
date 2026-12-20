import 'package:echo_vault/capture/pcm_framer.dart';
import 'package:echo_vault/segmentation/queued_segmenter.dart';
import 'package:echo_vault/segmentation/segment.dart';
import 'package:echo_vault/segmentation/segmenter.dart';
import 'package:echo_vault/vad/energy_vad.dart';
import 'package:flutter_test/flutter_test.dart';

import '../helpers/delayed_vad.dart';
import '../helpers/signals.dart';

List<PcmFrame> session(FrameSource src) => [
  ...src.run(
    silence(40) +
        speechLike(200) +
        silence(60) +
        speechLike(30) +
        silence(5) +
        speechLike(1000) +
        silence(40),
  ),
];

(int, int, bool) key(Segment s) =>
    (s.audioStartSample, s.audioEndSample, s.forcedSplit);

void main() {
  test('same segments and stats as the synchronous segmenter, in order, '
      'over two runs', () async {
    final src = FrameSource();
    final run0 = session(src);
    final run1 = src.run(speechLike(100) + silence(30));
    final sync = VadSegmenter(EnergyVad());
    final expected = [
      for (final f in run0) ...sync.add(f),
      ...sync.endRun(),
      for (final f in run1) ...sync.add(f),
      ...sync.endRun(),
    ];

    final q = QueuedVadSegmenter(DelayedEnergyVad());
    final got = <Segment>[];
    q.onSegments = got.addAll;
    for (final f in run0) {
      expect(q.add(f), isEmpty);
    }
    expect(q.endRun(), isEmpty);
    for (final f in run1) {
      q.add(f);
    }
    q.endRun();
    expect(
      q.stats.isBalanced,
      isTrue,
      reason: 'queued frames count as pending',
    );
    await q.idle;

    expect(got.map(key), expected.map(key));
    expect(
      [for (final s in got) s.seq],
      [for (var i = 0; i < got.length; i++) i],
    );
    expect(q.stats.toJson(), sync.stats.toJson());
    expect(got.first.vadType, 'energy');
    expect(q.vad.type, 'energy');
    expect(q.timing.micros, hasLength(run0.length + run1.length));
    expect(q.timing.failures, 0);
    expect(q.timing.maxQueued, greaterThan(1));
  });

  test('a failed VAD call keeps the frame as speech and is counted', () async {
    final frames = FrameSource().run(silence(100));
    final errors = <Object>[];
    final q = QueuedVadSegmenter(
      DelayedEnergyVad(failFrames: {for (var i = 30; i < 40; i++) i}),
      const VadSegmenterConfig(),
      null,
      null,
      (e, _) => errors.add(e),
    );
    final got = <Segment>[];
    q.onSegments = got.addAll;
    for (final f in frames) {
      q.add(f);
    }
    q.endRun();
    await q.idle;
    expect(q.timing.failures, 10);
    expect(errors, hasLength(10));
    // The 10 "speech" frames (320 ms) form one kept segment.
    expect(got, hasLength(1));
    expect(got.single.speechFrameCount, 10);
    final st = q.stats;
    expect(st.framesSeen, 100);
    expect(st.isBalanced, isTrue);
    expect(st.framesPending, 0);
  });

  test('timing percentiles', () {
    final t = VadTiming([5, 1, 3, 2, 4, 100, 7, 6, 9, 8], 3, 0);
    expect(t.percentile(50), 5);
    expect(t.percentile(95), 100);
    expect(t.toJson()['max_us'], 100);
    expect(VadTiming([], 0, 0).toJson()['p95_us'], 0);
  });
}
