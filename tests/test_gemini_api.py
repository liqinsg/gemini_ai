
import unittest
import sys
import os
from unittest.mock import patch, MagicMock

# Add the project root directory to the Python path to resolve the ModuleNotFoundError
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))


from unittest.mock import patch, MagicMock
import json
from utils.trading_core import get_latest_news_sentiment, get_news_risk_bias

class TestGeminiApi(unittest.TestCase):

    @patch('utils.trading_core.USE_GEMINI_AI', True)
    @patch('utils.trading_core.gemini_client')
    def test_get_latest_news_sentiment_success(self, mock_gemini_client):
        """
        Test get_latest_news_sentiment on successful API call.
        """
        # Arrange: Configure the mock to return a successful response
        mock_response = MagicMock()
        mock_response.text = "  Major news: JPY is strong.  "
        mock_gemini_client.models.generate_content.return_value = mock_response

        # Act: Call the function
        result = get_latest_news_sentiment()

        # Assert: Verify the function returns the correctly stripped text
        self.assertEqual(result, "Major news: JPY is strong.")
        mock_gemini_client.models.generate_content.assert_called_once()

    @patch('utils.trading_core.USE_GEMINI_AI', True)
    @patch('utils.trading_core.gemini_client')
    def test_get_latest_news_sentiment_api_error(self, mock_gemini_client):
        """
        Test get_latest_news_sentiment when the API call raises an exception.
        """
        # Arrange: Configure the mock to raise an exception
        mock_gemini_client.models.generate_content.side_effect = Exception("API Failure")

        # Act: Call the function
        result = get_latest_news_sentiment()

        # Assert: Verify the function returns the fallback string
        self.assertEqual(result, "No sentiment available")

    @patch('utils.trading_core.USE_GEMINI_AI', False)
    @patch('utils.trading_core.gemini_client')
    def test_get_latest_news_sentiment_disabled(self, mock_gemini_client):
        """
        Test get_latest_news_sentiment when Gemini is disabled via config.
        """
        # Act: Call the function
        result = get_latest_news_sentiment()

        # Assert: Verify it returns the disabled message and does not call the client
        self.assertEqual(result, "Gemini disabled")
        mock_gemini_client.models.generate_content.assert_not_called()

    @patch('utils.trading_core.USE_GEMINI_AI', True)
    @patch('utils.trading_core.gemini_client')
    def test_get_news_risk_bias_success(self, mock_gemini_client):
        """
        Test get_news_risk_bias on successful API call with valid JSON.
        """
        # Arrange
        mock_response = MagicMock()
        mock_response.text = '`json \n{"impact": 2, "bias": "BUY"}\n`'
        mock_gemini_client.models.generate_content.return_value = mock_response

        # Act
        result = get_news_risk_bias("EUR_USD")

        # Assert
        self.assertEqual(result, {"impact": 2, "bias": "BUY"})
        mock_gemini_client.models.generate_content.assert_called_once_with(
            model='gemini-3.5-flash',
            contents='Search high-impact events for EUR_USD next 24h. Return JSON: {"impact":0-3, "bias":"BUY/SELL/NEUTRAL"}',
            config=unittest.mock.ANY
        )

    @patch('utils.trading_core.USE_GEMINI_AI', True)
    @patch('utils.trading_core.gemini_client')
    def test_get_news_risk_bias_json_error(self, mock_gemini_client):
        """
        Test get_news_risk_bias when the API returns invalid JSON.
        """
        # Arrange
        mock_response = MagicMock()
        mock_response.text = "This is not JSON"
        mock_gemini_client.models.generate_content.return_value = mock_response

        # Act
        result = get_news_risk_bias("GBP_JPY")

        # Assert
        self.assertEqual(result, {"impact": 0, "bias": "NEUTRAL"})

    @patch('utils.trading_core.USE_GEMINI_AI', False)
    @patch('utils.trading_core.gemini_client')
    def test_get_news_risk_bias_disabled(self, mock_gemini_client):
        """
        Test get_news_risk_bias when Gemini is disabled.
        """
        # Act
        result = get_news_risk_bias("AUD_CAD")

        # Assert
        self.assertEqual(result, {"impact": 0, "bias": "NEUTRAL"})
        mock_gemini_client.models.generate_content.assert_not_called()

if __name__ == '__main__':
    unittest.main()