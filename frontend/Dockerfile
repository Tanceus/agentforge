FROM node:22-alpine AS build
WORKDIR /app
COPY package.json package-lock.json* ./
RUN npm install
COPY . .
RUN npm run build

FROM nginx:1.27-alpine
# The nginx image fills in TRUSTED_PROXY when the container starts.
ENV TRUSTED_PROXY=127.0.0.1
ENV NGINX_ENVSUBST_FILTER=TRUSTED_PROXY
COPY nginx.conf /etc/nginx/templates/default.conf.template
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
