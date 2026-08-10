"""Project-specific exceptions with messages suitable for command-line users."""


class StockBacktesterError(Exception):
    """Base class for expected project errors."""


class ConfigError(StockBacktesterError):
    """Raised when a configuration file is missing or invalid."""


class DataDownloadError(StockBacktesterError):
    """Raised when the market-data provider cannot return usable data."""


class DataSchemaError(StockBacktesterError):
    """Raised when provider columns do not match the expected schema."""


class DataValidationError(StockBacktesterError):
    """Raised when cleaned data contains validation errors."""


class BacktestError(StockBacktesterError):
    """Raised when a backtest cannot run with the supplied data or parameters."""
