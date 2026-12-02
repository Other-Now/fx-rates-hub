# Build context: repo root. Expects api/target/fxhub-api.jar (mvn -f api package).
FROM eclipse-temurin:21-jre
RUN useradd --system --uid 10001 fxhub
COPY api/target/fxhub-api.jar /app/fxhub-api.jar
USER 10001
EXPOSE 8080
ENTRYPOINT ["java", "-XX:MaxRAMPercentage=75", "-jar", "/app/fxhub-api.jar"]
