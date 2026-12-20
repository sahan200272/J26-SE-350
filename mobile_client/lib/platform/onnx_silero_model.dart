import 'dart:async';
import 'dart:typed_data';

import 'package:flutter_onnxruntime/flutter_onnxruntime.dart';

import '../vad/silero_vad.dart';

/// [SileroModel] on ONNX Runtime for Android (flutter_onnxruntime 1.10.0,
/// MIT; ONNX Runtime 1.28.0, CPU). The model is the bundled asset: nothing
/// is downloaded.
///
/// The recurrent state stays inside the native runtime as `OrtValue`s and
/// is passed straight back in; only the probability is read into Dart.
class OnnxSileroModel implements SileroModel {
  OnnxSileroModel._(this._session);

  final OrtSession _session;

  static Future<OnnxSileroModel>? _shared;

  /// One session for the whole app, created on first use.
  static Future<OnnxSileroModel> shared() => _shared ??= load();

  static Future<OnnxSileroModel> load({
    String asset = kSileroModelAsset,
  }) async {
    final session = await OnnxRuntime().createSessionFromAsset(
      asset,
      options: OrtSessionOptions(intraOpNumThreads: 1, interOpNumThreads: 1),
    );
    return OnnxSileroModel._(session);
  }

  @override
  Future<SileroStep> step(Float32List input, Object? state) async {
    final x = await OrtValue.fromList(input, [1, input.length]);
    final (OrtValue h, OrtValue c) = state is (OrtValue, OrtValue)
        ? state
        : (
            await OrtValue.fromList(Float32List(128), [1, 1, 128]),
            await OrtValue.fromList(Float32List(128), [1, 1, 128]),
          );
    try {
      final out = await _session.run({'input': x, 'h': h, 'c': c});
      final probs = out['speech_probs']!;
      final p = ((await probs.asFlattenedList()).first as num).toDouble();
      unawaited(probs.dispose());
      return SileroStep(p, (out['hn']!, out['cn']!));
    } finally {
      unawaited(x.dispose());
      if (state == null) {
        unawaited(h.dispose());
        unawaited(c.dispose());
      }
    }
  }

  @override
  Future<void> release(Object state) async {
    if (state case (final OrtValue h, final OrtValue c)) {
      await h.dispose();
      await c.dispose();
    }
  }
}
