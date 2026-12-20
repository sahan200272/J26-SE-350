import 'dart:async';
import 'dart:math' as math;

import '../capture/pcm_framer.dart';
import '../vad/vad.dart';
import 'segment.dart';
import 'segmenter.dart';

/// A [Segmenter] whose segments arrive later, through [onSegments], instead
/// of being returned by [Segmenter.add] and [Segmenter.endRun]. The owner
/// must await [idle] before it treats the session's segments as complete
/// (e.g. before the manifest is written, NFR7).
abstract interface class DeferredSegmenter implements Segmenter {
  set onSegments(void Function(List<Segment> segments)? callback);

  /// Completes when every frame and run end passed so far is processed.
  Future<void> get idle;

  /// Per-frame VAD time and queue depth, for the on-device measurement.
  VadTiming get timing;
}

/// Per-frame VAD time (from the call until the decision arrived), in
/// microseconds, and the largest number of frames waiting at once.
class VadTiming {
  VadTiming(this.micros, this.maxQueued, this.failures);

  final List<int> micros;
  final int maxQueued;

  /// Frames whose VAD call failed (each was treated as speech: kept).
  final int failures;

  int percentile(double p) {
    if (micros.isEmpty) return 0;
    final sorted = [...micros]..sort();
    final i = math.max(0, (p / 100 * sorted.length).ceil() - 1);
    return sorted[i];
  }

  Map<String, Object?> toJson() => {
    'frames': micros.length,
    'p50_us': percentile(50),
    'p95_us': percentile(95),
    'max_us': micros.isEmpty ? 0 : micros.reduce(math.max),
    'max_queued_frames': maxQueued,
    'failures': failures,
  };
}

/// Runs an [AsyncVad] in front of the app's [VadSegmenter]: frames are
/// classified strictly one after another in arrival order, and each frame
/// with its decision then goes through exactly the same segmenter code as
/// with [EnergyVad]. Pure Dart.
///
/// A VAD call that fails counts the frame as speech, so a runtime error can
/// cost bandwidth but never speech (NFR7); [VadTiming.failures] counts them
/// and [onError] reports them.
class QueuedVadSegmenter implements DeferredSegmenter {
  QueuedVadSegmenter(
    this.asyncVad, [
    VadSegmenterConfig settings = const VadSegmenterConfig(),
    String? sessionId,
    DateTime? sessionStartWallClock,
    this.onError,
    Stopwatch Function()? stopwatch,
  ]) : _preset = _PresetVad(asyncVad),
       _stopwatch = stopwatch ?? Stopwatch.new {
    _inner = VadSegmenter.forSession(
      _preset,
      settings,
      sessionId: sessionId,
      sessionStartWallClock: sessionStartWallClock,
    );
  }

  final AsyncVad asyncVad;
  final void Function(Object error, StackTrace stack)? onError;
  final _PresetVad _preset;
  final Stopwatch Function() _stopwatch;
  late final VadSegmenter _inner;

  Future<void> _tail = Future.value();
  int _queued = 0;
  int _maxQueued = 0;
  int _failures = 0;
  final _micros = <int>[];

  @override
  void Function(List<Segment> segments)? onSegments;

  @override
  Future<void> get idle => _tail;

  @override
  VadTiming get timing => VadTiming(List.of(_micros), _maxQueued, _failures);

  @override
  String get type => _inner.type;

  @override
  Map<String, Object?> get config => _inner.config;

  @override
  Vad get vad => _preset;

  @override
  bool get inSpeech => _inner.inSpeech;

  @override
  VadDecision? get lastDecision => _inner.lastDecision;

  /// Frames still waiting for their decision count as pending, so the NFR7
  /// identity holds at every moment.
  @override
  SegmenterStats get stats {
    final s = _inner.stats;
    return SegmenterStats(
      framesSeen: s.framesSeen + _queued,
      framesInSegments: s.framesInSegments,
      framesInDiscardedSegments: s.framesInDiscardedSegments,
      framesExcluded: s.framesExcluded,
      framesPending: s.framesPending + _queued,
      speechFrames: s.speechFrames,
      excludedSpeechFrames: s.excludedSpeechFrames,
      segmentsEmitted: s.segmentsEmitted,
      segmentsDiscarded: s.segmentsDiscarded,
      forcedSplits: s.forcedSplits,
      samplesInSegments: s.samplesInSegments,
    );
  }

  @override
  List<Segment> add(PcmFrame frame) {
    _queued++;
    _maxQueued = math.max(_maxQueued, _queued);
    _enqueue(() async {
      final watch = _stopwatch()..start();
      VadDecision decision;
      try {
        decision = await asyncVad.classify(frame);
      } catch (e, st) {
        _failures++;
        onError?.call(e, st);
        decision = const VadDecision(isSpeech: true, score: double.nan);
      }
      _micros.add(watch.elapsedMicroseconds);
      _queued--;
      _preset.next = decision;
      _deliver(_inner.add(frame));
    });
    return const [];
  }

  @override
  List<Segment> endRun() {
    _enqueue(() async => _deliver(_inner.endRun()));
    return const [];
  }

  void _enqueue(Future<void> Function() job) {
    _tail = _tail.then((_) => job()).catchError((Object e, StackTrace st) {
      onError?.call(e, st);
    });
  }

  void _deliver(List<Segment> segments) {
    if (segments.isNotEmpty) onSegments?.call(segments);
  }
}

/// The [Vad] the inner segmenter sees: it returns the decision the async
/// VAD has just made for this frame, and reports the async VAD's type and
/// config (segment and manifest metadata).
class _PresetVad implements Vad {
  _PresetVad(this.source);

  final AsyncVad source;
  VadDecision? next;

  @override
  String get type => source.type;

  @override
  Map<String, Object?> get config => source.config;

  @override
  VadDecision classify(PcmFrame frame) {
    final d = next;
    if (d == null) throw StateError('no decision for frame ${frame.index}');
    next = null;
    return d;
  }

  @override
  void reset() => source.reset();
}
