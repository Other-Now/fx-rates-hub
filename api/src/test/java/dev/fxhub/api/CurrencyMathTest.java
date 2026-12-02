package dev.fxhub.api;

import static org.assertj.core.api.Assertions.assertThat;

import java.math.BigDecimal;
import java.math.RoundingMode;

import org.junit.jupiter.api.Test;

import dev.fxhub.api.conversions.CurrencyMath;
import dev.fxhub.api.conversions.Iso4217;

class CurrencyMathTest {
    static BigDecimal d(String s) { return new BigDecimal(s); }

    @Test
    void crossesThroughBaseAndRoundsOnceToTargetMinorUnits() {
        // GBP -> JPY via EUR: 1250.50 * 174.81 / 0.83504
        BigDecimal r = CurrencyMath.convert(d("1250.50"), d("0.83504"), d("174.81"), 0, RoundingMode.HALF_UP);
        assertThat(r).isEqualByComparingTo("261784");   // 261,783.7528... -> 0 decimals for JPY
        assertThat(r.scale()).isZero();
    }

    @Test
    void exactTieFollowsTheRequestedMode() {
        // 1.25 * 1 / 1 at 1 decimal: a true tie
        assertThat(CurrencyMath.convert(d("1.25"), d("1"), d("1"), 1, RoundingMode.HALF_UP)).isEqualByComparingTo("1.3");
        assertThat(CurrencyMath.convert(d("1.25"), d("1"), d("1"), 1, RoundingMode.HALF_EVEN)).isEqualByComparingTo("1.2");
        // tie produced by the division: 1 * 1 / 8 = 0.125 -> 2 decimals
        assertThat(CurrencyMath.convert(d("1"), d("8"), d("1"), 2, RoundingMode.HALF_UP)).isEqualByComparingTo("0.13");
        assertThat(CurrencyMath.convert(d("1"), d("8"), d("1"), 2, RoundingMode.HALF_EVEN)).isEqualByComparingTo("0.12");
    }

    @Test
    void doubleGetsThisWrongBigDecimalDoesNot() {
        // 1.005 EUR -> USD at 1: double holds 1.00499999999999989..., so it rounds to 1.00
        assertThat(Math.round(1.005 * 1.0 * 100) / 100.0).isEqualTo(1.0);
        assertThat(CurrencyMath.convert(d("1.005"), d("1"), d("1"), 2, RoundingMode.HALF_UP)).isEqualByComparingTo("1.01");
    }

    @Test
    void iso4217MinorUnits() {
        assertThat(Iso4217.minorUnits("JPY").getAsInt()).isZero();
        assertThat(Iso4217.minorUnits("BHD").getAsInt()).isEqualTo(3);
        assertThat(Iso4217.minorUnits("CLF").getAsInt()).isEqualTo(4);
        assertThat(Iso4217.minorUnits("XAU")).isEmpty();     // no minor units: not convertible
        assertThat(Iso4217.minorUnits("HRK")).isEmpty();     // withdrawn
    }
}
