"""The emojis offered for a line of the cash flow, by theme. Any other one can be typed."""

import unicodedata

THEMES = {
    "Money and work": (
        "💼 💰 💶 💵 💳 🏦 🪙 💸 🧾 📈 📉 📊 💹 🏧 💎 🏆 🎖️ 🥇 👔 🧑‍💻 💻 🖥️ "
        "🖨️ 📅 📌 📎 📝 📁 📦 🏢 🏭 🏗️ 🛠️ 🔧 🔨 ⚙️ 🧰 🔬 🧪 📣 🤝 🎁 🧧"),
    "Home and bills": (
        "🏠 🏡 🏘️ 🏙️ 🔑 🚪 🛏️ 🛋️ 🪑 🚿 🛁 🚽 🧻 🧼 🧽 🧹 🧺 🪣 💡 ⚡ 🔌 🔋 "
        "💧 🚰 🔥 ♨️ ❄️ 🌡️ 🗑️ ♻️ 📱 ☎️ 📞 🌐 📶 📡 📺 📻 🛡️ 🔒 🧯 🚨 📬 ✉️ "
        "🪴 🌱 🌳 🏕️"),
    "Food and groceries": (
        "🛒 🛍️ 🍎 🍐 🍊 🍋 🍌 🍉 🍇 🍓 🫐 🍒 🍑 🥭 🍍 🥥 🥝 🍅 🥑 🥦 🥬 🥒 "
        "🌶️ 🌽 🥕 🧄 🧅 🥔 🍄 🥜 🍞 🥐 🥖 🥨 🥞 🧇 🧀 🍖 🍗 🥩 🥓 🍔 🍟 🍕 "
        "🌭 🥪 🌮 🌯 🥙 🍳 🍲 🥗 🍿 🍱 🍙 🍚 🍛 🍜 🍝 🍣 🍤 🥟 🦐 🦞 🍦 🍩 "
        "🍪 🎂 🍰 🧁 🍫 🍬 🍯 🥛 ☕ 🍵 🧃 🥤 🧋 🍺 🍻 🍷 🍸 🍹 🥂 🍾 🍽️ 🍴"),
    "Transport and travel": (
        "🚗 🚙 🚕 🚌 🚎 🏎️ 🚐 🚚 🚛 🚜 🏍️ 🛵 🛴 🚲 🚏 ⛽ 🅿️ 🚦 🚧 🚆 🚄 🚅 "
        "🚇 🚊 🚉 ✈️ 🛫 🛬 🚁 🚀 ⛵ 🚤 ⛴️ 🛳️ ⚓ 🗺️ 🧭 🧳 🎫 🏖️ 🏝️ ⛰️ 🏔️ 🌋 "
        "🏜️ 🏨 ⛺ 🗽 🗼 🏰 🎡 🌍 🌎 🌏"),
    "Health and sport": (
        "🏥 💊 💉 🩺 🩹 🦷 👓 🕶️ 🧠 ❤️ 🫀 🦴 🧴 🪥 💈 💇 💅 💄 🧖 🧘 🏋️ 🏃 "
        "🚶 🚴 🏊 🏄 ⛷️ 🏂 ⛸️ 🧗 🤸 ⚽ 🏀 🏈 ⚾ 🎾 🏐 🏉 🏓 🏸 🥊 🥋 ⛳ 🏹 "
        "🎣 🛹 🛼 🎿"),
    "Leisure and culture": (
        "🎬 🍿 🎮 🕹️ 🎲 ♟️ 🧩 🎯 🎳 🎰 🎵 🎶 🎧 🎤 🎸 🎹 🥁 🎺 🎻 🎷 🎨 🖌️ "
        "🎭 🎪 🎟️ 📷 📸 🎥 📚 📖 📰 ✏️ 🖊️ 🎓 🏫 🎒 🔭 🧶 🧵 🪡 🎉 🎊 🎈 🎃 "
        "🎄 ✨ 🎆 🪅"),
    "Clothes and objects": (
        "👕 👖 👗 👚 👘 🧥 🧦 🧤 🧣 👒 🎩 🧢 👑 👟 👞 👠 👢 🥾 👜 👛 🎒 🌂 "
        "☂️ 💍 ⌚ 📿 ⏰ ⏳ 🔦 🕯️ 🧸 🪞 🖼️ 🔪 ✂️ 🧲 🪜"),
    "Family and animals": (
        "👶 🧒 👧 👦 👩 👨 👵 👴 👪 👨‍👩‍👧 👨‍👩‍👧‍👦 🤰 🍼 🚼 💑 💒 💐 🌹 🌸 🌻 🌷 🍀 "
        "🐾 🐶 🐱 🐰 🐹 🐭 🦊 🐻 🐼 🐨 🐯 🦁 🐮 🐷 🐸 🐵 🐔 🐧 🐦 🦆 🦉 🦄 "
        "🐴 🐝 🦋 🐢 🐍 🐠 🐬 🐳 🦈"),
    "Faces and hands": (
        "😀 😄 😁 😂 🙂 😉 😊 😍 🥰 😘 😋 😎 🤩 🥳 🤔 🤨 😐 🙄 😏 😴 🤒 🤕 "
        "🤑 🤯 😱 😡 😭 🥲 👻 🤖 👽 💀 👍 👎 👏 🙌 🙏 💪 ✌️ 🤞 👋 👀 🫶"),
    "Symbols and weather": (
        "⭐ 🌟 💫 🔥 💥 💯 ✅ ❌ ⚠️ ❓ ❗ ➕ ➖ 🔁 🔔 🔕 🎯 🚫 🆕 🆓 🔴 🟠 "
        "🟡 🟢 🔵 🟣 🟤 ⚫ ⚪ 🧡 💛 💚 💙 💜 🖤 🤍 ☀️ 🌤️ ⛅ 🌧️ ⛈️ 🌈 🌙 🌊 "
        "🍂 🕊️ ☮️ ♾️"),
}


def themes() -> list[tuple[str, list[tuple[str, str]]]]:
    """Each theme with its emojis and the name of each, which the search reads."""
    return [(theme, [(emoji, unicodedata.name(emoji[0]).lower()) for emoji in emojis.split()])
            for theme, emojis in THEMES.items()]
