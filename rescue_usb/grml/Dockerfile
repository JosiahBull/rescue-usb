FROM debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates git dosfstools jo mmdebstrap moreutils mtools python3 rsync \
    socat squashfs-tools xorriso uidmap util-linux mount xz-utils \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --shell /bin/bash builder

USER builder
WORKDIR /home/builder
ARG GRML_COMMIT
RUN git init source && cd source && git fetch --depth=1 https://github.com/grml/grml-live "$GRML_COMMIT" && git checkout FETCH_HEAD

ARG DOTFILES_COMMIT=340eb09f13360a97559ba3ae12ae898aa5f007b1
RUN git init dots && cd dots && git fetch --depth=1 https://github.com/JosiahBull/dotfiles "$DOTFILES_COMMIT" \
    && git checkout FETCH_HEAD && git submodule update --init --depth=1
RUN set -e; \
    plugin() { \
        dir="dots/ohmyzsh/custom/plugins/$1"; \
        git init "$dir"; \
        git -C "$dir" fetch --depth=1 "https://github.com/zsh-users/$1" "$2"; \
        git -C "$dir" checkout FETCH_HEAD; \
    }; \
    plugin zsh-autosuggestions 85919cd1ffa7d2d5412f6d3fe437ebdbeeec4fc5; \
    plugin zsh-syntax-highlighting 0c549153c86faeac6078497c9c34a4abb11da001

COPY . /recipe/
ENTRYPOINT ["bash", "/recipe/build.sh"]
