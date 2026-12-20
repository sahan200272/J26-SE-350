import 'dart:math';

import 'package:echo_vault/capture/pcm_framer.dart';
import 'package:echo_vault/vad/energy_vad.dart';
import 'package:echo_vault/vad/vad.dart';

/// EnergyVad behind [AsyncVad], answering after a random delay (or failing
/// for chosen frames), to check that queueing changes nothing.
class DelayedEnergyVad implements AsyncVad {
  DelayedEnergyVad({this.seed = 1, this.failFrames = const {}});

  final int seed;
  final Set<int> failFrames;
  final _energy = EnergyVad();
  late final _rng = Random(seed);

  @override
  String get type => 'energy';

  @override
  Map<String, Object?> get config => _energy.config;

  @override
  Future<VadDecision> classify(PcmFrame frame) async {
    final d = _energy.classify(frame);
    await Future<void>.delayed(Duration(microseconds: _rng.nextInt(300)));
    if (failFrames.contains(frame.index)) throw StateError('model failed');
    return d;
  }

  @override
  void reset() => _energy.reset();
}
