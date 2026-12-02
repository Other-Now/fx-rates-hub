package dev.fxhub.api.web;

import java.nio.charset.StandardCharsets;
import java.security.InvalidKeyException;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.Arrays;
import java.util.Base64;
import java.util.List;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

import org.springframework.stereotype.Component;

import dev.fxhub.api.FxProperties;

/**
 * Opaque keyset cursors: base64url(fields) + "." + base64url(HMAC-SHA256(...)[0..16]).
 *
 * The MAC covers the tenant id and a hash of the query's filters, so a cursor cannot be edited, replayed by
 * another tenant, or reused with different filters. Fields are '\u001f'-separated strings; the cursor also
 * carries the as-of instant of the first page, so every page of one listing reads the same snapshot.
 */
@Component
public class CursorCodec {
    private static final Base64.Encoder ENC = Base64.getUrlEncoder().withoutPadding();
    private static final Base64.Decoder DEC = Base64.getUrlDecoder();
    private static final String SEP = "\u001f";

    private final SecretKeySpec key;

    public CursorCodec(FxProperties props) {
        this.key = new SecretKeySpec(props.cursorSecret().getBytes(StandardCharsets.UTF_8), "HmacSHA256");
    }

    public String encode(long tenantId, String scope, List<String> fields) {
        byte[] body = String.join(SEP, fields).getBytes(StandardCharsets.UTF_8);
        return ENC.encodeToString(body) + "." + ENC.encodeToString(mac(tenantId, scope, body));
    }

    public List<String> decode(long tenantId, String scope, String cursor, int expectedFields) {
        int dot = cursor.indexOf('.');
        try {
            if (dot < 0) throw new IllegalArgumentException();
            byte[] body = DEC.decode(cursor.substring(0, dot));
            byte[] tag = DEC.decode(cursor.substring(dot + 1));
            if (!MessageDigest.isEqual(tag, mac(tenantId, scope, body))) throw new IllegalArgumentException();
            List<String> f = Arrays.asList(new String(body, StandardCharsets.UTF_8).split(SEP, -1));
            if (f.size() != expectedFields) throw new IllegalArgumentException();
            return f;
        } catch (IllegalArgumentException e) {
            throw ApiException.badRequest("cursor is invalid, or belongs to a different query or API key's tenant");
        }
    }

    /** Hash of the filters a cursor is valid for. */
    public static String filterHash(Object... parts) {
        try {
            var md = MessageDigest.getInstance("SHA-256");
            for (Object p : parts) md.update((String.valueOf(p) + SEP).getBytes(StandardCharsets.UTF_8));
            return ENC.encodeToString(Arrays.copyOf(md.digest(), 12));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    private byte[] mac(long tenantId, String scope, byte[] body) {
        try {
            Mac m = Mac.getInstance("HmacSHA256");
            m.init(key);
            m.update((tenantId + SEP + scope + SEP).getBytes(StandardCharsets.UTF_8));
            return Arrays.copyOf(m.doFinal(body), 16);
        } catch (NoSuchAlgorithmException | InvalidKeyException e) {
            throw new IllegalStateException(e);
        }
    }
}
