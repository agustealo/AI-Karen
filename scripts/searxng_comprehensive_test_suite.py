#!/usr/bin/env python3
"""
Comprehensive Search Test Suite

This test suite provides comprehensive testing for search functionality across
all integration points:
- Direct SearXNG API testing
- Karen runtime integration testing
- Multi-level health check testing
- Engine performance testing
- Error handling testing
- Load testing

Usage: python scripts/searxng_comprehensive_test_suite.py
"""

import asyncio
import aiohttp
import pytest
import yaml
import json
import time
import logging
import statistics
from typing import Dict, List, Any, Optional, Tuple
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlparse
import sys
import os

# Setup logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

@dataclass
class TestResult:
    """Represents a test result"""
    test_name: str
    passed: bool
    duration: float
    message: str
    details: Dict[str, Any] = None

@dataclass
class SearchResult:
    """Represents a search result"""
    engine: str
    title: str
    url: str
    content: str
    score: float

class SearchTestSuite:
    """Comprehensive test suite for search functionality"""
    
    def __init__(self, searxng_url: str = "http://localhost:8080", karen_api_url: str = "http://localhost:8000"):
        self.searxng_url = searxng_url
        self.karen_api_url = karen_api_url
        self.results: List[TestResult] = []
        
        # Test queries
        self.test_queries = [
            "technology news",
            "artificial intelligence",
            "current events",
            "science breakthrough",
            "healthcare innovation",
            "climate change",
            "space exploration",
            "machine learning",
            "blockchain technology",
            "renewable energy"
        ]
        
        # Test engines
        self.test_engines = [
            "wikipedia",
            "wikidata", 
            "openstreetmap",
            "bing news",
            "reuters",
            "google news",
            "duckduckgo",
            "yandex"
        ]
        
        # Load configuration
        self.project_root = Path(__file__).parent.parent
        self.searxng_dir = self.project_root / "docker" / "searxng"
        self.settings_file = self.searxng_dir / "settings.yml"
        
        # Load settings if available
        self.settings = {}
        if self.settings_file.exists():
            with open(self.settings_file, 'r') as f:
                self.settings = yaml.safe_load(f)
        
        # Async client
        self.session: Optional[aiohttp.ClientSession] = None
    
    async def __aenter__(self):
        """Async context manager entry"""
        self.session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=30),
            headers={"User-Agent": "Search-Test-Suite/1.0"}
        )
        return self
    
    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit"""
        if self.session:
            await self.session.close()
    
    async def test_searxng_connectivity(self) -> TestResult:
        """Test basic SearXNG connectivity"""
        start_time = time.time()
        
        try:
            async with self.session.get(f"{self.searxng_url}/healthz") as response:
                if response.status == 200:
                    duration = time.time() - start_time
                    return TestResult(
                        test_name="SearXNG Connectivity",
                        passed=True,
                        duration=duration,
                        message="SearXNG is responding",
                        details={"status_code": response.status}
                    )
                else:
                    duration = time.time() - start_time
                    return TestResult(
                        test_name="SearXNG Connectivity",
                        passed=False,
                        duration=duration,
                        message=f"Unexpected status code: {response.status}",
                        details={"status_code": response.status}
                    )
        except Exception as e:
            duration = time.time() - start_time
            return TestResult(
                test_name="SearXNG Connectivity",
                passed=False,
                duration=duration,
                message=f"Connection failed: {str(e)}",
                details={"error": str(e)}
            )
    
    async def test_search_endpoint(self) -> TestResult:
        """Test search endpoint functionality"""
        start_time = time.time()
        
        try:
            # Test basic search
            params = {
                'q': 'test query',
                'format': 'json'
            }
            
            async with self.session.get(f"{self.searxng_url}/search", params=params) as response:
                if response.status == 200:
                    data = await response.json()
                    
                    if 'results' in data and len(data['results']) > 0:
                        duration = time.time() - start_time
                        return TestResult(
                            test_name="Search Endpoint",
                            passed=True,
                            duration=duration,
                            message=f"Search successful, {len(data['results'])} results",
                            details={
                                "result_count": len(data['results']),
                                "engines": data.get('engines', []),
                                "unresponsive_engines": data.get('unresponsive_engines', [])
                            }
                        )
                    else:
                        duration = time.time() - start_time
                        return TestResult(
                            test_name="Search Endpoint",
                            passed=False,
                            duration=duration,
                            message="Search returned no results",
                            details=data
                        )
                else:
                    duration = time.time() - start_time
                    return TestResult(
                        test_name="Search Endpoint",
                        passed=False,
                        duration=duration,
                        message=f"Search failed with status {response.status}",
                        details={"status_code": response.status}
                    )
        except Exception as e:
            duration = time.time() - start_time
            return TestResult(
                test_name="Search Endpoint",
                passed=False,
                duration=duration,
                message=f"Search test failed: {str(e)}",
                details={"error": str(e)}
            )
    
    async def test_engine_registration(self) -> TestResult:
        """Test engine registration status"""
        start_time = time.time()
        
        try:
            params = {
                'q': 'test',
                'format': 'json'
            }
            
            async with self.session.get(f"{self.searxng_url}/search", params=params) as response:
                if response.status == 200:
                    data = await response.json()
                    
                    engines = data.get('engines', [])
                    unresponsive = data.get('unresponsive_engines', [])
                    
                    if len(engines) > 0:
                        duration = time.time() - start_time
                        return TestResult(
                            test_name="Engine Registration",
                            passed=True,
                            duration=duration,
                            message=f"Registered engines: {len(engines)}, Unresponsive: {len(unresponsive)}",
                            details={
                                "registered_engines": engines,
                                "unresponsive_engines": unresponsive,
                                "total_engines": len(engines) + len(unresponsive)
                            }
                        )
                    else:
                        duration = time.time() - start_time
                        return TestResult(
                            test_name="Engine Registration",
                            passed=False,
                            duration=duration,
                            message="No engines registered",
                            details=data
                        )
                else:
                    duration = time.time() - start_time
                    return TestResult(
                        test_name="Engine Registration",
                        passed=False,
                        duration=duration,
                        message=f"Engine check failed with status {response.status}",
                        details={"status_code": response.status}
                    )
        except Exception as e:
            duration = time.time() - start_time
            return TestResult(
                test_name="Engine Registration",
                passed=False,
                duration=duration,
                message=f"Engine registration test failed: {str(e)}",
                details={"error": str(e)}
            )
    
    async def test_multi_query_performance(self) -> TestResult:
        """Test performance across multiple queries"""
        start_time = time.time()
        query_times = []
        successful_queries = 0
        
        for query in self.test_queries:
            query_start = time.time()
            
            try:
                params = {
                    'q': query,
                    'format': 'json'
                }
                
                async with self.session.get(f"{self.searxng_url}/search", params=params) as response:
                    if response.status == 200:
                        data = await response.json()
                        if 'results' in data and len(data['results']) > 0:
                            successful_queries += 1
                            query_times.append(time.time() - query_start)
                    else:
                        logger.warning(f"Query '{query}' failed with status {response.status}")
            except Exception as e:
                logger.warning(f"Query '{query}' failed: {str(e)}")
        
        total_duration = time.time() - start_time
        avg_query_time = statistics.mean(query_times) if query_times else 0
        success_rate = successful_queries / len(self.test_queries)
        
        return TestResult(
            test_name="Multi-Query Performance",
            passed=success_rate > 0.8,  # 80% success rate
            duration=total_duration,
            message=f"Success rate: {success_rate:.2%}, Avg query time: {avg_query_time:.2f}s",
            details={
                "total_queries": len(self.test_queries),
                "successful_queries": successful_queries,
                "success_rate": success_rate,
                "avg_query_time": avg_query_time,
                "query_times": query_times
            }
        )
    
    async def test_engine_specific_queries(self) -> TestResult:
        """Test queries with specific engines"""
        start_time = time.time()
        engine_results = {}
        
        for engine in self.test_engines:
            try:
                params = {
                    'q': f'{engine} test',
                    'format': 'json',
                    'engines': engine
                }
                
                async with self.session.get(f"{self.searxng_url}/search", params=params) as response:
                    if response.status == 200:
                        data = await response.json()
                        results = data.get('results', [])
                        engine_results[engine] = {
                            'success': len(results) > 0,
                            'result_count': len(results),
                            'response_time': data.get('response_time', 0)
                        }
                    else:
                        engine_results[engine] = {
                            'success': False,
                            'error': f"Status {response.status}"
                        }
            except Exception as e:
                engine_results[engine] = {
                    'success': False,
                    'error': str(e)
                }
        
        successful_engines = sum(1 for r in engine_results.values() if r['success'])
        success_rate = successful_engines / len(self.test_engines)
        
        return TestResult(
            test_name="Engine-Specific Queries",
            passed=success_rate > 0.6,  # 60% success rate
            duration=time.time() - start_time,
            message=f"Engine success rate: {success_rate:.2%} ({successful_engines}/{len(self.test_engines)})",
            details=engine_results
        )
    
    async def test_error_handling(self) -> TestResult:
        """Test error handling for various scenarios"""
        start_time = time.time()
        error_tests = []
        
        # Test 1: Empty query
        try:
            params = {'q': '', 'format': 'json'}
            async with self.session.get(f"{self.searxng_url}/search", params=params) as response:
                error_tests.append({
                    'test': 'Empty Query',
                    'status': response.status,
                    'success': response.status in [200, 400]
                })
        except Exception as e:
            error_tests.append({
                'test': 'Empty Query',
                'error': str(e)
            })
        
        # Test 2: Very long query
        try:
            long_query = 'a' * 1000
            params = {'q': long_query, 'format': 'json'}
            async with self.session.get(f"{self.searxng_url}/search", params=params) as response:
                error_tests.append({
                    'test': 'Long Query',
                    'status': response.status,
                    'success': response.status in [200, 400]
                })
        except Exception as e:
            error_tests.append({
                'test': 'Long Query',
                'error': str(e)
            })
        
        # Test 3: Invalid format
        try:
            params = {'q': 'test', 'format': 'invalid'}
            async with self.session.get(f"{self.searxng_url}/search", params=params) as response:
                error_tests.append({
                    'test': 'Invalid Format',
                    'status': response.status,
                    'success': response.status in [200, 400]
                })
        except Exception as e:
            error_tests.append({
                'test': 'Invalid Format',
                'error': str(e)
            })
        
        # Calculate success rate
        successful_tests = sum(1 for test in error_tests if isinstance(test, dict) and test.get('success', False))
        total_tests = len(error_tests)
        success_rate = successful_tests / total_tests if total_tests > 0 else 0
        
        return TestResult(
            test_name="Error Handling",
            passed=success_rate > 0.8,  # 80% success rate
            duration=time.time() - start_time,
            message=f"Error handling success rate: {success_rate:.2%}",
            details=error_tests
        )
    
    async def test_karen_api_integration(self) -> TestResult:
        """Test Karen API integration"""
        start_time = time.time()
        
        try:
            # Test search via Karen API
            payload = {
                'query': 'test integration',
                'max_results': 5
            }
            
            async with self.session.post(
                f"{self.karen_api_url}/api/v1/search",
                json=payload,
                headers={'Content-Type': 'application/json'}
            ) as response:
                if response.status == 200:
                    data = await response.json()
                    
                    if 'results' in data and len(data['results']) > 0:
                        duration = time.time() - start_time
                        return TestResult(
                            test_name="Karen API Integration",
                            passed=True,
                            duration=duration,
                            message=f"Karen API search successful, {len(data['results'])} results",
                            details={
                                "result_count": len(data['results']),
                                "provider": data.get('provider'),
                                "response_time": data.get('response_time')
                            }
                        )
                    else:
                        duration = time.time() - start_time
                        return TestResult(
                            test_name="Karen API Integration",
                            passed=False,
                            duration=duration,
                            message="Karen API returned no results",
                            details=data
                        )
                else:
                    duration = time.time() - start_time
                    return TestResult(
                        test_name="Karen API Integration",
                        passed=False,
                        duration=duration,
                        message=f"Karen API failed with status {response.status}",
                        details={"status_code": response.status}
                    )
        except Exception as e:
            duration = time.time() - start_time
            return TestResult(
                test_name="Karen API Integration",
                passed=False,
                duration=duration,
                message=f"Karen API integration test failed: {str(e)}",
                details={"error": str(e)}
            )
    
    async def test_load_performance(self) -> TestResult:
        """Test load performance with concurrent requests"""
        start_time = time.time()
        concurrent_requests = 10
        test_query = "load test"
        
        async def make_request():
            try:
                params = {
                    'q': test_query,
                    'format': 'json'
                }
                async with self.session.get(f"{self.searxng_url}/search", params=params) as response:
                    return {
                        'success': response.status == 200,
                        'status': response.status,
                        'response_time': time.time() - start_time
                    }
            except Exception as e:
                return {
                    'success': False,
                    'error': str(e)
                }
        
        # Make concurrent requests
        tasks = [make_request() for _ in range(concurrent_requests)]
        results = await asyncio.gather(*tasks)
        
        successful_requests = sum(1 for r in results if r['success'])
        success_rate = successful_requests / concurrent_requests
        
        response_times = [r['response_time'] for r in results if 'response_time' in r]
        avg_response_time = statistics.mean(response_times) if response_times else 0
        
        return TestResult(
            test_name="Load Performance",
            passed=success_rate > 0.9,  # 90% success rate
            duration=time.time() - start_time,
            message=f"Load test: {success_rate:.2%} success rate, avg response: {avg_response_time:.2f}s",
            details={
                "concurrent_requests": concurrent_requests,
                "successful_requests": successful_requests,
                "success_rate": success_rate,
                "avg_response_time": avg_response_time,
                "max_response_time": max(response_times) if response_times else 0,
                "min_response_time": min(response_times) if response_times else 0
            }
        )
    
    async def run_all_tests(self) -> List[TestResult]:
        """Run all tests"""
        logger.info("Starting comprehensive search test suite")
        
        tests = [
            self.test_searxng_connectivity,
            self.test_search_endpoint,
            self.test_engine_registration,
            self.test_multi_query_performance,
            self.test_engine_specific_queries,
            self.test_error_handling,
            self.test_karen_api_integration,
            self.test_load_performance
        ]
        
        # Run all tests
        for test_func in tests:
            logger.info(f"Running {test_func.__name__}")
            result = await test_func()
            self.results.append(result)
            
            if result.passed:
                logger.info(f"✓ {test_func.__name__}: {result.message}")
            else:
                logger.error(f"✗ {test_func.__name__}: {result.message}")
        
        return self.results
    
    def generate_report(self) -> str:
        """Generate test report"""
        report = []
        report.append("Search Test Suite Report")
        report.append("=" * 50)
        report.append("")
        
        # Summary
        passed_tests = sum(1 for r in self.results if r.passed)
        total_tests = len(self.results)
        success_rate = passed_tests / total_tests if total_tests > 0 else 0
        
        report.append(f"Summary:")
        report.append(f"  Total Tests: {total_tests}")
        report.append(f"  Passed: {passed_tests}")
        report.append(f"  Failed: {total_tests - passed_tests}")
        report.append(f"  Success Rate: {success_rate:.2%}")
        report.append("")
        
        # Test results
        for result in self.results:
            status = "✓ PASS" if result.passed else "✗ FAIL"
            report.append(f"{status} {result.test_name} ({result.duration:.2f}s)")
            report.append(f"  Message: {result.message}")
            
            if result.details:
                report.append("  Details:")
                for key, value in result.details.items():
                    if isinstance(value, dict):
                        report.append(f"    {key}:")
                        for sub_key, sub_value in value.items():
                            report.append(f"      {sub_key}: {sub_value}")
                    else:
                        report.append(f"    {key}: {value}")
            
            report.append("")
        
        # Recommendations
        failed_tests = [r for r in self.results if not r.passed]
        if failed_tests:
            report.append("Recommendations:")
            for test in failed_tests:
                if test.test_name == "SearXNG Connectivity":
                    report.append("  - Check if SearXNG container is running")
                    report.append("  - Verify network connectivity")
                elif test.test_name == "Search Endpoint":
                    report.append("  - Check SearXNG configuration")
                    report.append("  - Verify search engines are properly configured")
                elif test.test_name == "Engine Registration":
                    report.append("  - Review engine configuration in settings.yml")
                    report.append("  - Check for required contact_url configuration")
                elif test.test_name == "Multi-Query Performance":
                    report.append("  - Investigate slow queries")
                    report.append("  - Check server performance")
                elif test.test_name == "Karen API Integration":
                    report.append("  - Verify Karen API is running")
                    report.append("  - Check API configuration")
                elif test.test_name == "Load Performance":
                    report.append("  - Consider adding rate limiting")
                    report.append("  - Check server resources")
        
        return "\n".join(report)


async def main():
    """Main function"""
    # Parse command line arguments
    searxng_url = "http://localhost:8080"
    karen_api_url = "http://localhost:8000"
    
    if len(sys.argv) > 1:
        searxng_url = sys.argv[1]
    if len(sys.argv) > 2:
        karen_api_url = sys.argv[2]
    
    logger.info(f"Running test suite with SearXNG URL: {searxng_url}")
    logger.info(f"Running test suite with Karen API URL: {karen_api_url}")
    
    # Run test suite
    async with SearchTestSuite(searxng_url, karen_api_url) as suite:
        results = await suite.run_all_tests()
        
        # Generate and print report
        report = suite.generate_report()
        print(report)
        
        # Return appropriate exit code
        passed_tests = sum(1 for r in results if r.passed)
        total_tests = len(results)
        
        if passed_tests == total_tests:
            logger.info("All tests passed!")
            sys.exit(0)
        elif passed_tests > 0:
            logger.warning(f"{passed_tests}/{total_tests} tests passed")
            sys.exit(1)
        else:
            logger.error("No tests passed!")
            sys.exit(2)


if __name__ == "__main__":
    asyncio.run(main())