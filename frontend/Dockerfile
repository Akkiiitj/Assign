FROM node:22-alpine AS build
WORKDIR /src
COPY frontend/package.json ./package.json
RUN npm install --no-audit --no-fund
COPY frontend/index.html ./index.html
COPY frontend/vite.config.js ./vite.config.js
COPY frontend/src ./src
RUN npm run build

FROM nginx:1.27-alpine
COPY infra/nginx/nginx.conf /etc/nginx/nginx.conf
COPY --from=build /src/dist /usr/share/nginx/html
