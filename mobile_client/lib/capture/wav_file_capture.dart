import 'dart:async';
import 'dart:io';
import 'dart:typed_data';

import '../session/clock.dart';
import 'audio_capture.dart';
import 'pcm_framer.dart';
import 'wav_reader.dart';

/// Test-only [AudioCapture] that plays a WAV file into the app instead of
/// the microphone, in real time, so that different builds (e.g. EnergyVad and
/// Silero VAD) can be compared on exactly the same samples on the phone.
/// Never used in release builds (see `kWavInput` in `main.dart`).
///
/// The first sample of the file is the first sample of the session. [pause]
/// holds the position and [resume] continues from it. At the end of the file
/// the stream reports [CaptureEnded], which stops the session normally.
///
/// The file must be 16 kHz mono PCM16. Pure Dart: no Flutter imports.
class WavFileCapture implements AudioCapture {
  WavFileCapture(
    this._path, {
    this.tick = const Duration(milliseconds: 40),
    Clock? clock,
    this.log,
  }) : _clock = clock ?? StopwatchClock();

  final Future<String> _path;

  /// How often the samples that are due are delivered.
  final Duration tick;

  final Clock _clock;
  final void Function(String message)? log;

  final _pcm = StreamController<Uint8List>.broadcast();
  Uint8List _data = Uint8List(0);
  int _position = 0; // bytes already delivered
  int _runStartPosition = 0;
  Duration _runStart = Duration.zero;
  Timer? _timer;

  @override
  Stream<Uint8List> get pcm => _pcm.stream;

  @override
  Future<void> start() async {
    if (_timer != null) return;
    final path = await _path;
    final file = File(path);
    if (!file.existsSync()) {
      throw CaptureFailure('test input not found: $path');
    }
    final WavPcm wav;
    try {
      wav = readWav(await file.readAsBytes());
    } on FormatException catch (e) {
      throw CaptureFailure('test input is not a usable WAV: ${e.message}');
    }
    if (wav.sampleRate != kSampleRate ||
        wav.channels != kChannels ||
        wav.bitsPerSample != 16) {
      throw CaptureFailure(
        'test input must be $kSampleRate Hz mono 16-bit, not '
        '${wav.sampleRate} Hz, ${wav.channels} ch, ${wav.bitsPerSample}-bit',
      );
    }
    _data = Uint8List.sublistView(wav.data, 0, wav.sampleCount * 2);
    _position = 0;
    log?.call(
      '[wav-input] playing $path: ${wav.sampleCount} samples '
      '(${samplesToDuration(wav.sampleCount).inMilliseconds} ms)',
    );
    _run();
  }

  @override
  Future<void> pause() async => _halt();

  @override
  Future<void> resume() async {
    if (_timer == null) _run();
  }

  @override
  Future<void> stop() async => _halt();

  void _run() {
    _runStart = _clock.now();
    _runStartPosition = _position;
    _timer = Timer.periodic(tick, (_) => _deliverDue());
  }

  void _halt() {
    _timer?.cancel();
    _timer = null;
  }

  /// Delivers every sample due by now. The amount comes from the clock, not
  /// from counting ticks, so late ticks neither lose samples nor drift.
  void _deliverDue() {
    final elapsed = _clock.now() - _runStart;
    final due =
        _runStartPosition +
        2 *
            (elapsed.inMicroseconds *
                kSampleRate ~/
                Duration.microsecondsPerSecond);
    final end = due < _data.length ? due : _data.length;
    if (end > _position) {
      _pcm.add(Uint8List.sublistView(_data, _position, end));
      _position = end;
    }
    if (_position >= _data.length) {
      _halt();
      log?.call('[wav-input] finished: ${_position ~/ 2} samples delivered');
      _pcm.addError(const CaptureEnded());
    }
  }
}
