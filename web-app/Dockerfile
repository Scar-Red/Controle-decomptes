FROM node:24-bookworm-slim AS node-tools
FROM composer:2 AS composer-tools

FROM php:8.5-cli-bookworm AS php-runtime
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl unixodbc-dev \
    && curl -fsSL https://packages.microsoft.com/config/debian/12/packages-microsoft-prod.deb -o /tmp/microsoft-prod.deb \
    && dpkg -i /tmp/microsoft-prod.deb \
    && rm /tmp/microsoft-prod.deb \
    && apt-get update \
    && ACCEPT_EULA=Y apt-get install -y --no-install-recommends msodbcsql18 \
    && docker-php-ext-install -j"$(nproc)" bcmath pcntl \
    && pecl install pdo_sqlsrv-5.13.3 \
    && docker-php-ext-enable pdo_sqlsrv \
    && rm -rf /var/lib/apt/lists/* /tmp/pear
RUN printf 'upload_max_filesize=20M\npost_max_size=24M\n' > "$PHP_INI_DIR/conf.d/uploads.ini"

FROM php-runtime AS application-build
RUN apt-get update && apt-get install -y --no-install-recommends unzip && rm -rf /var/lib/apt/lists/*
COPY --from=composer-tools /usr/bin/composer /usr/local/bin/composer
COPY --from=node-tools /usr/local/bin/node /usr/local/bin/node
COPY --from=node-tools /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm
WORKDIR /app
COPY composer.json composer.lock package.json package-lock.json .npmrc ./
RUN composer install --no-dev --prefer-dist --no-interaction --no-scripts --no-autoloader \
    && npm ci --no-audit --no-fund
COPY . .
RUN mkdir -p bootstrap/cache storage/app/private storage/framework/cache/data storage/framework/sessions storage/framework/views storage/logs \
    && composer dump-autoload --no-dev --optimize --no-interaction \
    && npm run build \
    && rm -rf node_modules

FROM php-runtime AS app
WORKDIR /app
COPY --from=application-build --chown=www-data:www-data /app /app
USER www-data
EXPOSE 8000
CMD ["php", "artisan", "serve", "--host=0.0.0.0", "--port=8000"]
