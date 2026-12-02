package dev.fxhub.api.conversions;

import java.math.BigDecimal;
import java.math.MathContext;
import java.math.RoundingMode;

/**
 * All conversion arithmetic. Rates are "units of X per 1 unit of the provider's base" (EUR or USD), so any
 * pair crosses through the base:  amount_to = amount * q(to) / q(from).
 *
 * The multiplication is exact, and BigDecimal.divide(divisor, scale, mode) returns the quotient correctly
 * rounded at the target scale: one rounding, at the end, to the target currency's minor units.
 * The cross rate shown to callers is informational and is never used to compute the amount.
 */
public final class CurrencyMath {
    public static final MathContext DISPLAY = new MathContext(18, RoundingMode.HALF_EVEN);

    private CurrencyMath() {}

    public static BigDecimal convert(BigDecimal amount, BigDecimal qFrom, BigDecimal qTo, int scale, RoundingMode mode) {
        if (qFrom.signum() <= 0 || qTo.signum() <= 0) throw new IllegalArgumentException("rates must be positive");
        return amount.multiply(qTo).divide(qFrom, scale, mode);
    }

    public static BigDecimal crossRate(BigDecimal qFrom, BigDecimal qTo) {
        return qTo.divide(qFrom, DISPLAY).stripTrailingZeros();
    }
}
