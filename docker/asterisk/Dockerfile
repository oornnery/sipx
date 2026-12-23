FROM andrius/asterisk:22

COPY config/ /etc/asterisk/
COPY --chmod=755 entrypoint.sh /usr/local/bin/lab-entrypoint.sh

ENTRYPOINT ["/usr/local/bin/lab-entrypoint.sh"]
CMD ["asterisk", "-f", "-vvv", "-U", "asterisk", "-p"]
