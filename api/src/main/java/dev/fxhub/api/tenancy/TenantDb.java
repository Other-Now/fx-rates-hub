package dev.fxhub.api.tenancy;

import java.util.function.Function;

import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Component;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.TransactionDefinition;
import org.springframework.transaction.support.TransactionTemplate;

import dev.fxhub.api.FxProperties;
import dev.fxhub.api.auth.Principal;

/**
 * The only way the API touches tenant-scoped tables.
 *
 * Safe path: one transaction, and `set_config('app.tenant_id', id, true)` (is_local = true), so the setting
 * lives exactly as long as the transaction, on the one connection the transaction holds. Row-level security
 * policies read it via current_tenant(). Nothing tenant-specific survives the connection's return to the pool.
 *
 * Unsafe path (control only, fxhub.unsafe-session-tenant=true): session-level set_config and no transaction.
 * Every JdbcClient call then borrows *some* pooled connection, so the query can run on a connection whose
 * session setting was left there by another tenant's request.
 */
@Component
public class TenantDb {
    private final JdbcClient jdbc;
    private final TransactionTemplate readTx;
    private final TransactionTemplate writeTx;
    private final boolean unsafe;

    public TenantDb(JdbcClient jdbc, PlatformTransactionManager tm, FxProperties props) {
        this.jdbc = jdbc;
        this.readTx = new TransactionTemplate(tm);
        this.readTx.setReadOnly(true);
        this.readTx.setIsolationLevel(TransactionDefinition.ISOLATION_REPEATABLE_READ); // one snapshot for all queries
        this.writeTx = new TransactionTemplate(tm);
        this.unsafe = props.unsafeSessionTenant();
    }

    public <T> T read(Principal p, Function<JdbcClient, T> work) {
        return run(readTx, p, work);
    }

    public <T> T write(Principal p, Function<JdbcClient, T> work) {
        return run(writeTx, p, work);
    }

    private <T> T run(TransactionTemplate tx, Principal p, Function<JdbcClient, T> work) {
        if (unsafe) {
            jdbc.sql("select set_config('app.tenant_id', :t, false)").param("t", Long.toString(p.tenantId()))
                    .query(String.class).single();
            return work.apply(jdbc);
        }
        return tx.execute(status -> {
            jdbc.sql("select set_config('app.tenant_id', :t, true)").param("t", Long.toString(p.tenantId()))
                    .query(String.class).single();
            return work.apply(jdbc);
        });
    }
}
