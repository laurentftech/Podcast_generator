// Detection of the speakers of a script.
// Must give the same results as find_speakers() and split_speaker_line() in
// generate_podcast.py: tests/test_speakers.py compares them.
const NAME_PARTICLES = new Set(['de', 'du', 'des', 'la', 'le', 'les', 'van', 'von', 'der', 'den', 'di', 'da', 'el', 'of', 'the', 'and', 'et']);
const NAME_ARTICLES = new Set(['le', 'la', 'les', 'un', 'une', 'the', 'el', 'der', 'die', 'das']);
const NOT_IN_NAMES = /[,;!?"«»…]/;

// Splits 'label: text' into [label, text]. Returns null if the colon cannot follow a name.
function splitLabel(line) {
    const colon = line.indexOf(':');
    if (colon < 0) return null;
    const label = line.slice(0, colon).trim();
    const text = line.slice(colon + 1).trim();
    const isTime = /[0-9]$/.test(line.slice(0, colon)) && /^[0-9]/.test(line.slice(colon + 1));
    if (!label || !text || isTime || text.startsWith('//')) return null;
    return [label, text];
}

function looksLikeName(label) {
    // Ignore what may surround a name: '**John**', 'John (angry)', '[happy] John'
    const name = label.replace(/\([^()]*\)|\[[^\[\]]*\]/g, ' ').replace(/^[\s*_#-]+|[\s*_#-]+$/g, '');
    const words = name.split(/\s+/).filter(Boolean);
    if (words.length === 0 || words.length > 4 || NOT_IN_NAMES.test(name)) return false;
    const startsLikeName = word => /^\p{L}/u.test(word) && !/^\p{Ll}/u.test(word);
    if (!startsLikeName(words[0])) return false;
    // 'Le narrateur', but not 'Il dit'
    if (words.length === 2 && NAME_ARTICLES.has(words[0].toLowerCase())) return true;
    return words.slice(1).every(word =>
        startsLikeName(word.replace(/^[dl]['’]/, '')) || /^[0-9]/.test(word) || NAME_PARTICLES.has(word));
}

// Returns the Set of the speakers of a script. knownSpeakers: names that have a voice.
function findSpeakers(scriptText, knownSpeakers) {
    const known = new Set([...knownSpeakers].map(name => name.toLowerCase())); // 'john' is a typo for 'John', not text
    const counts = new Map();
    for (const line of scriptText.split(/\r\n|\r|\n/)) {
        const parts = splitLabel(line);
        if (parts) counts.set(parts[0], (counts.get(parts[0]) || 0) + 1);
    }
    const isRepeated = (label, count) =>
        count > 1 && label.split(/\s+/).length <= 3 && /^\p{L}/u.test(label) && !NOT_IN_NAMES.test(label);
    return new Set([...counts].filter(([label, count]) =>
        known.has(label.toLowerCase()) || looksLikeName(label) || isRepeated(label, count)).map(([label]) => label));
}

// Splits 'Speaker: text' into [speaker, text]. Returns null if the line does not start with one of the speakers.
function splitSpeakerLine(line, speakers) {
    const parts = splitLabel(line);
    return parts && speakers.has(parts[0]) ? parts : null;
}
