"""Unit tests for CLI message size parsing."""

import pytest


def parse_message_sizes(message_sizes_str: str) -> list[float]:
    """
    Parse message sizes from CLI string format.

    Format: Comma-separated numbers (e.g., "256", "1,256,1024")

    Args:
        message_sizes_str: Comma-separated message sizes

    Returns:
        List of message sizes as floats

    Raises:
        ValueError: If parsing fails
    """
    return [float(x.strip()) for x in message_sizes_str.split(",")]


class TestMessageSizeParsing:
    """Test CLI message size parsing logic."""

    def test_single_size(self):
        """Test parsing single message size."""
        result = parse_message_sizes("256")
        assert result == [256.0]

    def test_multiple_sizes(self):
        """Test parsing multiple message sizes."""
        result = parse_message_sizes("1,256,1024")
        assert result == [1.0, 256.0, 1024.0]

    def test_sizes_with_spaces(self):
        """Test that spaces around numbers are handled."""
        result = parse_message_sizes("1, 256, 1024")
        assert result == [1.0, 256.0, 1024.0]

    def test_many_spaces(self):
        """Test excessive whitespace is handled."""
        result = parse_message_sizes("  1  ,  256  ,  1024  ")
        assert result == [1.0, 256.0, 1024.0]

    def test_float_sizes(self):
        """Test parsing fractional message sizes."""
        result = parse_message_sizes("0.5,1.5,256.25")
        assert result == [0.5, 1.5, 256.25]

    def test_large_sizes(self):
        """Test parsing large message sizes."""
        result = parse_message_sizes("1024,2048,4096,8192")
        assert result == [1024.0, 2048.0, 4096.0, 8192.0]

    def test_very_small_sizes(self):
        """Test parsing very small message sizes."""
        result = parse_message_sizes("0.001,0.01,0.1")
        assert result == [0.001, 0.01, 0.1]

    def test_mixed_int_and_float(self):
        """Test mixing integer and float sizes."""
        result = parse_message_sizes("1,1.5,2,2.5")
        assert result == [1.0, 1.5, 2.0, 2.5]

    def test_scientific_notation(self):
        """Test parsing scientific notation."""
        result = parse_message_sizes("1e3,2.56e2,1.024e3")
        assert result == [1000.0, 256.0, 1024.0]

    def test_empty_string_raises_error(self):
        """Test that empty string raises ValueError."""
        with pytest.raises(ValueError):
            parse_message_sizes("")

    def test_invalid_number_raises_error(self):
        """Test that non-numeric value raises ValueError."""
        with pytest.raises(ValueError):
            parse_message_sizes("256,abc,1024")

    def test_trailing_comma_raises_error(self):
        """Test that trailing comma causes ValueError (empty string in list)."""
        with pytest.raises(ValueError):
            parse_message_sizes("256,1024,")

    def test_leading_comma_raises_error(self):
        """Test that leading comma causes ValueError."""
        with pytest.raises(ValueError):
            parse_message_sizes(",256,1024")

    def test_double_comma_raises_error(self):
        """Test that double comma causes ValueError."""
        with pytest.raises(ValueError):
            parse_message_sizes("256,,1024")

    def test_only_comma_raises_error(self):
        """Test that only comma raises ValueError."""
        with pytest.raises(ValueError):
            parse_message_sizes(",")

    def test_preserves_order(self):
        """Test that order of message sizes is preserved."""
        result = parse_message_sizes("1024,256,512,1")
        assert result == [1024.0, 256.0, 512.0, 1.0]

    def test_allows_duplicates(self):
        """Test that duplicate sizes are allowed."""
        result = parse_message_sizes("256,256,256")
        assert result == [256.0, 256.0, 256.0]

    def test_negative_sizes_parsed(self):
        """Test that negative sizes are parsed (validation happens elsewhere)."""
        result = parse_message_sizes("-1,256")
        assert result == [-1.0, 256.0]

    def test_zero_size(self):
        """Test that zero is parsed."""
        result = parse_message_sizes("0,256")
        assert result == [0.0, 256.0]
