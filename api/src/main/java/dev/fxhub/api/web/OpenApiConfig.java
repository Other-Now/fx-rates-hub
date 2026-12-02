package dev.fxhub.api.web;

import io.swagger.v3.oas.models.Components;
import io.swagger.v3.oas.models.OpenAPI;
import io.swagger.v3.oas.models.info.Info;
import io.swagger.v3.oas.models.security.SecurityRequirement;
import io.swagger.v3.oas.models.security.SecurityScheme;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

import dev.fxhub.api.auth.ApiKeyFilter;

@Configuration
public class OpenApiConfig {
    @Bean
    OpenAPI fxhubOpenApi() {
        return new OpenAPI()
                .info(new Info().title("fx-rates-hub").version("v1")
                        .description("FX reference rates with as-of (bitemporal) reads, decimal conversions, "
                                + "per-tenant entitlements. Rates and amounts are decimal strings. Errors are RFC 9457 problem+json."))
                .components(new Components().addSecuritySchemes("apiKey",
                        new SecurityScheme().type(SecurityScheme.Type.APIKEY).in(SecurityScheme.In.HEADER).name(ApiKeyFilter.HEADER)))
                .addSecurityItem(new SecurityRequirement().addList("apiKey"));
    }
}
