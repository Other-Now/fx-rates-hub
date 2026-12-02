package dev.fxhub.api;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.util.List;

import org.junit.jupiter.api.Test;

import dev.fxhub.api.web.ApiException;
import dev.fxhub.api.web.CursorCodec;

class CursorCodecTest {
    final CursorCodec codec = new CursorCodec(new FxProperties("0123456789abcdef-test", 5000, false, false, null));

    @Test
    void roundTrip() {
        String c = codec.encode(7, "rates", List.of("f", "2026-01-01T00:00Z", "2026-01-05", "ecb", "USD"));
        assertThat(codec.decode(7, "rates", c, 5)).containsExactly("f", "2026-01-01T00:00Z", "2026-01-05", "ecb", "USD");
    }

    @Test
    void boundToTenantAndScope() {
        String c = codec.encode(7, "rates", List.of("a", "b"));
        assertThatThrownBy(() -> codec.decode(8, "rates", c, 2)).isInstanceOf(ApiException.class);
        assertThatThrownBy(() -> codec.decode(7, "conversions", c, 2)).isInstanceOf(ApiException.class);
    }

    @Test
    void tamperingIsDetected() {
        String c = codec.encode(7, "rates", List.of("a", "2026-01-05"));
        String body = c.substring(0, c.indexOf('.'));
        String flipped = body.substring(0, body.length() - 1) + (body.endsWith("A") ? "B" : "A") + c.substring(c.indexOf('.'));
        assertThatThrownBy(() -> codec.decode(7, "rates", flipped, 2)).isInstanceOf(ApiException.class);
        assertThatThrownBy(() -> codec.decode(7, "rates", "garbage", 2)).isInstanceOf(ApiException.class);
    }
}
