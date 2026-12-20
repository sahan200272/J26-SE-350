import 'dart:typed_data';

import '../capture/pcm_framer.dart';
import 'vad.dart';

/// Model file bundled with the app (Silero VAD v6, MIT; the same file the PC
/// pipeline uses, `hub_speech_pipeline/vad/silero.py`, so both can be
/// compared frame by frame).
const kSileroModelAsset = 'assets/models/silero_vad_v6.onnx';
const kSileroModelSha256 =
    '4cbf549b8326f60f80f2536d9eefeb450a9abe83365a098031c89719f1be17d2';

/// Samples of the previous frame put in front of each 512-sample frame.
const kSileroContextSamples = 64;

/// One model step: speech probability and the opaque recurrent state to pass
/// to the next step.
class SileroStep {
  const SileroStep(this.probability, this.state);

  final double probability;
  final Object state;
}

/// Runs the Silero network. [step] gets 576 samples in [-1, 1] (64 of
/// context + the 512-sample frame) and the previous state (null: zeros), and
/// returns the probability and the new state. [release] frees a state the
/// caller no longer needs. Pure-Dart interface so the VAD logic can be
/// tested without a native runtime.
abstract interface class SileroModel {
  Future<SileroStep> step(Float32List input, Object? state);

  Future<void> release(Object state);
}

/// Silero VAD (neural; proposed approach) behind [AsyncVad].
///
/// Each frame's [PcmFrame.validSamples] samples are scaled to [-1, 1]
/// (padding stays zero), the last [kSileroContextSamples] samples of the
/// previous frame are put in front, and the model's recurrent state is
/// carried from frame to frame. Speech when the probability is at least
/// [threshold]. [VadDecision.score] is the probability.
class SileroVad implements AsyncVad {
  SileroVad(this.model, {this.threshold = 0.5})
    : assert(threshold > 0 && threshold < 1);

  final SileroModel model;
  final double threshold;

  final _context = Float32List(kSileroContextSamples);
  Object? _state;

  @override
  String get type => 'silero';

  @override
  Map<String, Object?> get config => {
    'threshold': threshold,
    'model': 'silero_vad_v6.onnx',
    'model_sha256': kSileroModelSha256,
  };

  /// The 576 model inputs for [frame] (exposed for tests).
  Float32List inputFor(PcmFrame frame) {
    final input = Float32List(kSileroContextSamples + frame.samples.length);
    input.setAll(0, _context);
    for (var i = 0; i < frame.validSamples; i++) {
      input[kSileroContextSamples + i] = frame.samples[i] / 32768.0;
    }
    return input;
  }

  @override
  Future<VadDecision> classify(PcmFrame frame) async {
    final input = inputFor(frame);
    final previous = _state;
    final result = await model.step(input, previous);
    _state = result.state;
    if (previous != null) await model.release(previous);
    _context.setAll(0, input.sublist(input.length - kSileroContextSamples));
    return VadDecision(
      isSpeech: result.probability >= threshold,
      score: result.probability,
    );
  }

  @override
  void reset() {
    _context.fillRange(0, _context.length, 0);
    final state = _state;
    _state = null;
    if (state != null) model.release(state).ignore();
  }
}
