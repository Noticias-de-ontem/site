"""Update the small preference model from confirmed editorial decisions."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from editorial_preferences import train


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--posts", default="pending_posts.json")
    parser.add_argument("--output", default="editorial_preferences_model.json")
    args = parser.parse_args()
    posts = json.loads(Path(args.posts).read_text(encoding="utf-8"))
    model = train(posts)
    output = Path(args.output)
    content = json.dumps(model, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    if not output.exists() or output.read_text(encoding="utf-8") != content:
        output.write_text(content, encoding="utf-8")
    print(
        f"Confirmed positives: {model['positives']}; explicit negatives: {model['negatives']}; "
        f"semantic vectors: {model.get('semantic_examples', 0)}"
    )


if __name__ == "__main__":
    main()
