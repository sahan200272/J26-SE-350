import 'dart:typed_data';

import 'package:echo_vault/capture/pcm_framer.dart';
import 'package:echo_vault/vad/silero_vad.dart';
import 'package:flutter_test/flutter_test.dart';

import '../helpers/signals.dart';

/// Fake network: probability = mean |input| of the frame part, state =
/// step count. Records every call.
class FakeSileroModel implements SileroModel {
  final inputs = <Float32List>[];
  final states = <Object?>[];
  final released = <Object>[];

  @override
  Future<SileroStep> step(Float32List input, Object? state) async {
    inputs.add(Float32List.fromList(input));
    states.add(state);
    var sum = 0.0;
    for (var i = kSileroContextSamples; i < input.length; i++) {
      sum += input[i].abs();
    }
    return SileroStep(
      sum / (input.length - kSileroContextSamples),
      ((state as int?) ?? 0) + 1,
    );
  }

  @override
  Future<void> release(Object state) async => released.add(state);
}

void main() {
  test('inputs: previous 64 samples in front, scaled to [-1, 1]', () async {
    final model = FakeSileroModel();
    final vad = SileroVad(model);
    final frames = FrameSource().run(rampSampleFrames(3));
    for (final f in frames) {
      await vad.classify(f);
    }
    expect(model.inputs, hasLength(3));
    expect(model.inputs[0].length, 576);
    // First frame: zero context.
    expect(model.inputs[0].sublist(0, 64), everyElement(0.0));
    for (var k = 0; k < 3; k++) {
      final f = frames[k];
      expect(model.inputs[k][64], closeTo(f.samples[0] / 32768.0, 1e-7));
      expect(model.inputs[k][575], closeTo(f.samples[511] / 32768.0, 1e-7));
    }
    // Later frames: the previous frame's last 64 samples.
    for (var i = 0; i < 64; i++) {
      expect(
        model.inputs[1][i],
        closeTo(frames[0].samples[448 + i] / 32768.0, 1e-7),
      );
    }
  });

  test('state is carried, the old one released; reset starts over', () async {
    final model = FakeSileroModel();
    final vad = SileroVad(model);
    final frames = FrameSource().run(silence(3));
    for (final f in frames) {
      await vad.classify(f);
    }
    expect(model.states, [null, 1, 2]);
    expect(model.released, [1, 2]);
    vad.reset();
    await Future<void>.delayed(Duration.zero);
    expect(model.released, [1, 2, 3]);
    await vad.classify(frames.first);
    expect(model.states.last, isNull);
    expect(model.inputs.last.sublist(0, 64), everyElement(0.0));
  });

  test('threshold on the probability; score is the probability', () async {
    final vad = SileroVad(FakeSileroModel(), threshold: 0.05);
    final loud = FrameSource().run(tone(1, amplitude: 8000)).single;
    final quiet = FrameSource().run(silence(1)).single;
    final d1 = await vad.classify(loud);
    final d2 = await vad.classify(quiet);
    expect(d1.isSpeech, isTrue);
    expect(d1.score, greaterThan(0.05));
    expect(d2.isSpeech, isFalse);
    expect(d2.score, 0.0);
    expect(vad.type, 'silero');
    expect(vad.config['threshold'], 0.05);
    expect(vad.config['model_sha256'], kSileroModelSha256);
  });

  test('a padded last frame feeds zeros after its valid samples', () async {
    final model = FakeSileroModel();
    final vad = SileroVad(model);
    final frame = FrameSource()
        .run(tone(1, amplitude: 8000).sublist(0, 100))
        .single;
    expect(frame.validSamples, 100);
    await vad.classify(frame);
    expect(model.inputs.single.sublist(64 + 100), everyElement(0.0));
    expect(frame.samples.length, kFrameSamples);
  });
}

/// [frames] frames of a ramp covering the 16-bit range.
List<int> rampSampleFrames(int frames) => [
  for (var i = 0; i < frames * kFrameSamples; i++) ((i * 7919) % 65536) - 32768,
];
