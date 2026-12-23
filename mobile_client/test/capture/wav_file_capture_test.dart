import 'dart:async';
import 'dart:io';
import 'dart:typed_data';

import 'package:echo_vault/capture/audio_capture.dart';
import 'package:echo_vault/capture/wav_file_capture.dart';
import 'package:echo_vault/capture/wav_writer.dart';
import 'package:echo_vault/main.dart' show kWavInput, recordedAppVersion;
import 'package:flutter_test/flutter_test.dart';

import '../helpers/fake_clock.dart';
import '../helpers/pcm.dart';

/// Real timer ticks are 1 ms; how much audio is due comes from [clock].
const tick = Duration(milliseconds: 1);

void main() {
  late Directory dir;
  late FakeClock clock;
  late WavFileCapture capture;
  late BytesBuilder received;
  late List<Object> errors;
  late Completer<void> ended;
  final samples = Int16List.fromList(rampSamples(4001));

  WavFileCapture open(String path) {
    final c = WavFileCapture(Future.value(path), tick: tick, clock: clock);
    received = BytesBuilder();
    errors = [];
    ended = Completer();
    c.pcm.listen(
      received.add,
      onError: (Object e) {
        errors.add(e);
        if (!ended.isCompleted) ended.complete();
      },
    );
    return c;
  }

  Future<void> ticks() => Future<void>.delayed(tick * 20);

  setUp(() async {
    dir = await Directory.systemTemp.createTemp('wav_input');
    clock = FakeClock();
    await File('${dir.path}/in.wav').writeAsBytes(encodeWav(samples));
    capture = open('${dir.path}/in.wav');
  });
  tearDown(() async {
    await capture.stop();
    await dir.delete(recursive: true);
  });

  test('delivers in real time: only what is due, then the end', () async {
    await capture.start();
    await ticks();
    expect(received.length, 0);

    clock.advance(const Duration(milliseconds: 100));
    await ticks();
    expect(received.length, 1600 * 2);
    expect(errors, isEmpty);

    clock.advance(const Duration(seconds: 1));
    await ended.future;
    expect(errors, [isA<CaptureEnded>()]);
    expect(received.toBytes(), pcmBytes(samples)); // bit-exact, none lost
  });

  test('pause holds the position, resume continues from it', () async {
    await capture.start();
    clock.advance(const Duration(milliseconds: 100));
    await ticks();
    await capture.pause();
    clock.advance(const Duration(seconds: 5));
    await ticks();
    expect(received.length, 1600 * 2);

    await capture.resume();
    clock.advance(const Duration(milliseconds: 50));
    await ticks();
    expect(received.length, 2400 * 2);

    clock.advance(const Duration(seconds: 1));
    await ended.future;
    expect(received.toBytes(), pcmBytes(samples));
  });

  test('a new session starts again from the first sample', () async {
    for (var i = 0; i < 2; i++) {
      received.clear();
      ended = Completer();
      await capture.start();
      clock.advance(const Duration(seconds: 1));
      await ended.future;
      await capture.stop();
      expect(received.toBytes(), pcmBytes(samples));
    }
  });

  test('a missing or unsuitable file is a clear failure', () async {
    capture = open('${dir.path}/none.wav');
    await expectLater(
      capture.start(),
      throwsA(
        isA<CaptureFailure>().having(
          (e) => e.message,
          'message',
          contains('none.wav'),
        ),
      ),
    );

    await File('${dir.path}/8k.wav')
        .writeAsBytes(encodeWav(samples, sampleRate: 8000));
    capture = open('${dir.path}/8k.wav');
    await expectLater(
      capture.start(),
      throwsA(
        isA<CaptureFailure>().having(
          (e) => e.message,
          'message',
          contains('8000 Hz'),
        ),
      ),
    );

    await File('${dir.path}/text.wav').writeAsString('not audio at all');
    capture = open('${dir.path}/text.wav');
    await expectLater(capture.start(), throwsA(isA<CaptureFailure>()));
  });

  test('off by default; test sessions are marked in app_version', () {
    expect(kWavInput, isEmpty);
    expect(recordedAppVersion('1.0.0+1'), '1.0.0+1');
    expect(
      recordedAppVersion('1.0.0+1', wavInput: 'clip.wav'),
      '1.0.0+1 test-input:clip.wav',
    );
  });
}
