/* djai native DSP core.
 *
 * The audio hot paths - voice-over ducking and the equal-power crossfade -
 * implemented as a tiny shared library (see Makefile). Python loads it via
 * ctypes (djai/native.py) and falls back to the numpy implementations when
 * the library is not built, so this is an optimization, never a requirement.
 *
 * Audio is stereo interleaved float32, one "frame" = 2 floats. All envelope
 * math mirrors the numpy versions (np.linspace semantics: both endpoints
 * included) so the two implementations stay bit-comparable.
 */

#include <math.h>
#include <stddef.h>

#define CHANNELS 2
#define HALF_PI 1.57079632679489661923f

static inline float clip1(float x)
{
    return x > 1.0f ? 1.0f : (x < -1.0f ? -1.0f : x);
}

/* np.linspace(a, b, n)[i] */
static inline float lerp_step(float a, float b, long i, long n)
{
    if (n <= 1)
        return a;
    return a + (b - a) * (float)i / (float)(n - 1);
}

/* Duck `music` under a voice-over, in place. Mirrors transition.duck_in's
 * inner loop: gain ramps 1 -> duck_gain over `fade` frames starting at
 * `start`, holds while the voice plays, ramps back over the remainder of
 * `region`, and the (pre-normalized) voice is added `fade` frames after
 * `start`. The caller has already bounds-checked and normalized. */
void djai_duck_mix(float *music, long music_frames,
                   const float *voice, long voice_frames,
                   long start, long fade, float duck_gain)
{
    long region = music_frames - start;
    long want = fade + voice_frames + fade;
    if (region > want)
        region = want;
    if (region <= 0)
        return;

    long attack = fade < region ? fade : region;
    long hold_end = fade + voice_frames;
    if (hold_end > region)
        hold_end = region;
    long release = region - hold_end;

    for (long i = 0; i < region; i++) {
        float g;
        if (i < attack)
            g = lerp_step(1.0f, duck_gain, i, attack);
        else if (i < hold_end)
            g = duck_gain;
        else
            g = lerp_step(duck_gain, 1.0f, i - hold_end, release);
        music[(start + i) * CHANNELS] *= g;
        music[(start + i) * CHANNELS + 1] *= g;
    }
    for (long i = 0; i < voice_frames; i++) {
        long f = start + fade + i;
        music[f * CHANNELS] += voice[i * CHANNELS];
        music[f * CHANNELS + 1] += voice[i * CHANNELS + 1];
    }
    for (long i = 0; i < region; i++) {
        music[(start + i) * CHANNELS] = clip1(music[(start + i) * CHANNELS]);
        music[(start + i) * CHANNELS + 1] = clip1(music[(start + i) * CHANNELS + 1]);
    }
}

/* Equal-power crossfade of two segments into dst (n = max(na, nb) frames,
 * shorter segment padded with silence). Mirrors sequencer._crossfade:
 * gain_out = cos(t*pi/2), gain_in = sin(t*pi/2), t = linspace(0, 1, n). */
void djai_equal_power_mix(const float *out_seg, long na,
                          const float *in_seg, long nb,
                          float *dst, long n)
{
    for (long i = 0; i < n; i++) {
        float t = n > 1 ? (float)i / (float)(n - 1) : 0.0f;
        float g_out = cosf(t * HALF_PI);
        float g_in = sinf(t * HALF_PI);
        for (int ch = 0; ch < CHANNELS; ch++) {
            float acc = 0.0f;
            if (i < na)
                acc += out_seg[i * CHANNELS + ch] * g_out;
            if (i < nb)
                acc += in_seg[i * CHANNELS + ch] * g_in;
            dst[i * CHANNELS + ch] = clip1(acc);
        }
    }
}
