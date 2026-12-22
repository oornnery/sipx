FROM alpine:3.22

RUN apk add --no-cache sipp

WORKDIR /scenarios
COPY *.xml /scenarios/

ENTRYPOINT ["sipp"]
