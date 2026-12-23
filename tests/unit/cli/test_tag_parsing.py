"""Unit tests for CLI tag parsing."""

from typing import Union


def parse_tags(tags_str: str) -> dict[str, Union[str, bool, float]]:
    """
    Parse tags from CLI string format.

    Format: key=value,key2=value2
    Values are auto-parsed as bool, float, or string.

    Args:
        tags_str: Comma-separated key=value pairs

    Returns:
        Dict with parsed tags
    """
    tags_dict: dict[str, Union[str, bool, float]] = {}
    if not tags_str:
        return tags_dict

    for tag_pair in tags_str.split(","):
        if "=" in tag_pair:
            key, value_str = tag_pair.split("=", 1)
            # Try to parse as number/bool, fall back to string
            key = key.strip()
            value_str = value_str.strip()
            value: Union[str, bool, float]
            if value_str.lower() in ("true", "false"):
                value = value_str.lower() == "true"
            else:
                try:
                    value = float(value_str)
                except ValueError:
                    value = value_str
            tags_dict[key] = value
    return tags_dict


class TestTagParsing:
    """Test CLI tag parsing logic."""

    def test_empty_string(self):
        """Test parsing empty tag string."""
        result = parse_tags("")
        assert result == {}

    def test_single_string_tag(self):
        """Test parsing single string tag."""
        result = parse_tags("run=baseline")
        assert result == {"run": "baseline"}

    def test_multiple_string_tags(self):
        """Test parsing multiple string tags."""
        result = parse_tags("run=baseline,optimizer=sgd,model=resnet50")
        assert result == {"run": "baseline", "optimizer": "sgd", "model": "resnet50"}

    def test_integer_tag(self):
        """Test parsing integer tag."""
        result = parse_tags("batch_size=128")
        assert result == {"batch_size": 128.0}  # Parsed as float
        assert isinstance(result["batch_size"], float)

    def test_float_tag(self):
        """Test parsing float tag."""
        result = parse_tags("learning_rate=0.001")
        assert result == {"learning_rate": 0.001}
        assert isinstance(result["learning_rate"], float)

    def test_boolean_true_tag(self):
        """Test parsing boolean true tag."""
        result = parse_tags("debug=true")
        assert result == {"debug": True}
        assert isinstance(result["debug"], bool)

    def test_boolean_false_tag(self):
        """Test parsing boolean false tag."""
        result = parse_tags("use_cache=false")
        assert result == {"use_cache": False}
        assert isinstance(result["use_cache"], bool)

    def test_boolean_case_insensitive(self):
        """Test boolean parsing is case insensitive."""
        result = parse_tags("a=True,b=FALSE,c=TrUe")
        assert result == {"a": True, "b": False, "c": True}

    def test_mixed_types(self):
        """Test parsing mixed tag types."""
        result = parse_tags("run=baseline,lr=0.001,epochs=100,distributed=true")
        assert result == {"run": "baseline", "lr": 0.001, "epochs": 100.0, "distributed": True}

    def test_spaces_trimmed(self):
        """Test that spaces around keys and values are trimmed."""
        result = parse_tags(" run = baseline , lr = 0.001 ")
        assert result == {"run": "baseline", "lr": 0.001}

    def test_value_with_equals(self):
        """Test value containing equals sign (only first split)."""
        result = parse_tags("url=http://example.com?foo=bar")
        assert result == {"url": "http://example.com?foo=bar"}

    def test_tag_without_equals_ignored(self):
        """Test that malformed tags without equals are ignored."""
        result = parse_tags("goodtag=value,badtag,another=good")
        assert result == {"goodtag": "value", "another": "good"}

    def test_negative_numbers(self):
        """Test parsing negative numbers."""
        result = parse_tags("temp=-5.5,offset=-10")
        assert result == {"temp": -5.5, "offset": -10.0}

    def test_scientific_notation(self):
        """Test parsing scientific notation."""
        result = parse_tags("lr=1e-5,threshold=2.5e-3")
        assert result == {"lr": 1e-5, "threshold": 2.5e-3}
