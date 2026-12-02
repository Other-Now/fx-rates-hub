package dev.fxhub.api.web;

import org.springframework.context.annotation.Configuration;
import org.springframework.web.servlet.config.annotation.InterceptorRegistry;
import org.springframework.web.servlet.config.annotation.WebMvcConfigurer;

import dev.fxhub.api.auth.ScopeInterceptor;

@Configuration
public class WebConfig implements WebMvcConfigurer {
    private final ScopeInterceptor scopes;

    public WebConfig(ScopeInterceptor scopes) {
        this.scopes = scopes;
    }

    @Override
    public void addInterceptors(InterceptorRegistry registry) {
        registry.addInterceptor(scopes).addPathPatterns("/v1/**");
    }
}
