#!/usr/bin/env python3
"""
SearXNG Security Audit Script

This script audits security policies and protects operator configuration
for the SearXNG deployment.

Responsibilities:
1. Audit outbound request policy
2. Check query minimization
3. Review upstream data disclosure
4. Validate rate limits
5. Check retrieved-content injection protections
6. Verify network exposure restrictions
7. Protect operator configuration and secrets
8. Ensure no public search endpoint exposure

Usage: python scripts/searxng_security_audit.py
"""

import os
import sys
import yaml
import json
import logging
import re
from pathlib import Path
from typing import Dict, List, Any, Optional
from dataclasses import dataclass
from urllib.parse import urlparse

# Setup logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

@dataclass
class SecurityFinding:
    """Represents a security finding"""
    severity: str  # 'critical', 'high', 'medium', 'low', 'info'
    category: str
    title: str
    description: str
    recommendation: str
    affected_files: List[str] = None

class SearXNGSecurityAuditor:
    """Auditor for SearXNG security policies"""
    
    def __init__(self, project_root: str):
        self.project_root = Path(project_root)
        self.searxng_dir = self.project_root / "docker" / "searxng"
        self.settings_file = self.searxng_dir / "settings.yml"
        self.governed_settings_file = self.searxng_dir / "settings.governed.yml"
        self.env_file = self.project_root / ".env"
        self.compose_file = self.project_root / "docker-compose.yml"
        
        self.findings: List[SecurityFinding] = []
        
        # Security patterns
        self.secret_patterns = [
            r'secret_key\s*=\s*[\'"]{1,3}[^\'"]{8,}[\'"]{1,3}',
            r'contact_url\s*=\s*mailto:[^@\s]+@[^@\s]+\.[^@\s]+',
            r'password\s*=\s*[\'"]{1,3}[^\'"]{8,}[\'"]{1,3}',
            r'api_key\s*=\s*[\'"]{1,3}[^\'"]{8,}[\'"]{1,3}',
        ]
        
        self.allowed_origins = [
            "localhost",
            "127.0.0.1",
            "192.168.",
            "10.",
            "172.(1[6-9]|2[0-9]|3[01]).",
        ]
    
    def audit_network_exposure(self) -> List[SecurityFinding]:
        """Audit network exposure configuration"""
        findings = []
        
        # Check docker-compose.yml for network restrictions
        if self.compose_file.exists():
            with open(self.compose_file, 'r') as f:
                compose_data = yaml.safe_load(f)
            
            searxng_service = compose_data.get('services', {}).get('searxng', {})
            ports = searxng_service.get('ports', [])
            
            # Check for unrestricted ports
            for port_mapping in ports:
                if isinstance(port_mapping, str):
                    # Extract host port
                    host_port = port_mapping.split(':')[0]
                    
                    # Check if it's bound to all interfaces
                    if ':' in port_mapping:
                        host_interface = port_mapping.split(':')[0]
                        if not any(host_interface.startswith(prefix) for prefix in self.allowed_origins):
                            findings.append(SecurityFinding(
                                severity='high',
                                category='network_exposure',
                                title='Unrestricted Network Exposure',
                                description=f'Port {host_port} is exposed without proper restrictions',
                                recommendation=f'Bind to localhost only: 127.0.0.1:{host_port}',
                                affected_files=[str(self.compose_file)]
                            ))
        
        return findings
    
    def audit_configuration_secrets(self) -> List[SecurityFinding]:
        """Audit configuration for secrets exposure"""
        findings = []
        
        # Check environment file
        if self.env_file.exists():
            with open(self.env_file, 'r') as f:
                env_content = f.read()
            
            # Check for hardcoded secrets
            for pattern in self.secret_patterns:
                matches = re.findall(pattern, env_content, re.IGNORECASE)
                if matches:
                    findings.append(SecurityFinding(
                        severity='critical',
                        category='secrets',
                        title='Hardcoded Secrets Detected',
                        description=f'Potential secrets found in configuration: {matches[:3]}',
                        recommendation='Use environment variables or secure secret management',
                        affected_files=[str(self.env_file)]
                    ))
        
        # Check settings files for contact URL
        for settings_file in [self.settings_file, self.governed_settings_file]:
            if settings_file.exists():
                with open(settings_file, 'r') as f:
                    settings_content = f.read()
                
                # Check for contact URL in settings file (should be in env)
                if 'contact_url:' in settings_content and not '${SEARXNG_CONTACT_URL}' in settings_content:
                    findings.append(SecurityFinding(
                        severity='medium',
                        category='configuration',
                        title='Contact URL in Settings File',
                        description='Contact URL should be configured via environment variable',
                        recommendation='Move contact_url to environment variable: ${SEARXNG_CONTACT_URL}',
                        affected_files=[str(settings_file)]
                    ))
        
        return findings
    
    def audit_query_minimization(self) -> List[SecurityFinding]:
        """Audit query minimization and data collection"""
        findings = []
        
        if self.settings_file.exists():
            with open(self.settings_file, 'r') as f:
                settings = yaml.safe_load(f)
            
            # Check for excessive data collection
            if settings.get('search', {}).get('formats') == ['html', 'json']:
                findings.append(SecurityFinding(
                    severity='low',
                    category='privacy',
                    title='Multiple Response Formats',
                    description='Both HTML and JSON formats enabled increases data exposure',
                    recommendation='Consider using only JSON format for reduced data collection',
                    affected_files=[str(self.settings_file)]
                ))
            
            # Check for tracking features
            if settings.get('general', {}).get('debug', False):
                findings.append(SecurityFinding(
                    severity='medium',
                    category='privacy',
                    title='Debug Mode Enabled',
                    description='Debug mode may expose sensitive information in logs',
                    recommendation='Disable debug mode in production',
                    affected_files=[str(self.settings_file)]
                ))
        
        return findings
    
    def audit_rate_limiting(self) -> List[SecurityFinding]:
        """Audit rate limiting configuration"""
        findings = []
        
        if self.settings_file.exists():
            with open(self.settings_file, 'r') as f:
                settings = yaml.safe_load(f)
            
            # Check if limiter is disabled
            server_settings = settings.get('server', {})
            if server_settings.get('limiter') == False:
                findings.append(SecurityFinding(
                    severity='medium',
                    category='rate_limiting',
                    title='Rate Limiting Disabled',
                    description='Rate limiting is disabled, making service vulnerable to abuse',
                    recommendation='Enable rate limiting or implement request throttling',
                    affected_files=[str(self.settings_file)]
                ))
        
        # Check Docker Compose for resource limits
        if self.compose_file.exists():
            with open(self.compose_file, 'r') as f:
                compose_data = yaml.safe_load(f)
            
            searxng_service = compose_data.get('services', {}).get('searxng', {})
            deploy = searxng_service.get('deploy', {})
            resources = deploy.get('resources', {})
            
            if not resources.get('limits'):
                findings.append(SecurityFinding(
                    severity='medium',
                    category='resource_protection',
                    title='No Resource Limits',
                    description='No resource limits configured, service could be overwhelmed',
                    recommendation='Set memory and CPU limits in docker-compose.yml',
                    affected_files=[str(self.compose_file)]
                ))
        
        return findings
    
    def audit_upstream_disclosure(self) -> List[SecurityFinding]:
        """Audit upstream data disclosure protection"""
        findings = []
        
        if self.settings_file.exists():
            with open(self.settings_file, 'r') as f:
                settings = yaml.safe_load(f)
            
            # Check for user agent customization
            user_agent = settings.get('user_agent', {}).get('default', '')
            if 'Mozilla' in user_agent and 'KarenAI' in user_agent:
                findings.append(SecurityFinding(
                    severity='low',
                    category='privacy',
                    title='Custom User Agent',
                    description='Custom user agent identifies the service',
                    recommendation='Consider using a more generic user agent for privacy',
                    affected_files=[str(self.settings_file)]
                ))
            
            # Check for image proxy
            if settings.get('server', {}).get('image_proxy', False):
                findings.append(SecurityFinding(
                    severity='medium',
                    category='privacy',
                    title='Image Proxy Enabled',
                    description='Image proxy may expose server to malicious content',
                    recommendation='Disable image proxy unless specifically needed',
                    affected_files=[str(self.settings_file)]
                ))
        
        return findings
    
    def audit_engine_security(self) -> List[SecurityFinding]:
        """Audit engine-specific security considerations"""
        findings = []
        
        if self.settings_file.exists():
            with open(self.settings_file, 'r') as f:
                settings = yaml.safe_load(f)
            
            engines = settings.get('engines', {})
            
            # Check for potentially problematic engines
            for engine_name, engine_config in engines.items():
                if isinstance(engine_config, dict):
                    # Check if potentially problematic engines are enabled
                    if engine_name in ['tor', 'ahmia', 'torch']:
                        findings.append(SecurityFinding(
                            severity='high',
                            category='engine_security',
                            title=f'Potentially Problematic Engine: {engine_name}',
                            description=f'Engine {engine_name} may access sensitive content',
                            recommendation='Review if this engine is necessary for your use case',
                            affected_files=[str(self.settings_file)]
                        ))
                    
                    # Check timeout settings
                    timeout = engine_config.get('timeout', 0)
                    if timeout > 10:
                        findings.append(SecurityFinding(
                            severity='low',
                            category='performance',
                            title=f'High Timeout for {engine_name}',
                            description=f'Engine {engine_name} has high timeout ({timeout}s)',
                            recommendation='Consider reducing timeout for better performance',
                            affected_files=[str(self.settings_file)]
                        ))
        
        return findings
    
    def audit_container_security(self) -> List[SecurityFinding]:
        """Audit container security configuration"""
        findings = []
        
        if self.compose_file.exists():
            with open(self.compose_file, 'r') as f:
                compose_data = yaml.safe_load(f)
            
            searxng_service = compose_data.get('services', {}).get('searxng', {})
            
            # Check for privileged mode
            if searxng_service.get('privileged', False):
                findings.append(SecurityFinding(
                    severity='critical',
                    category='container_security',
                    title='Privileged Container',
                    description='Container runs in privileged mode, security risk',
                    recommendation='Remove privileged mode unless absolutely necessary',
                    affected_files=[str(self.compose_file)]
                ))
            
            # Check for volume mounts
            volumes = searxng_service.get('volumes', [])
            for volume in volumes:
                if isinstance(volume, str) and ':' in volume:
                    host_path = volume.split(':')[0]
                    if '/' in host_path and not host_path.startswith('./'):
                        findings.append(SecurityFinding(
                            severity='high',
                            category='container_security',
                            title='Host Volume Mount',
                            description=f'Host path {host_path} mounted in container',
                            recommendation='Use read-only mounts where possible',
                            affected_files=[str(self.compose_file)]
                        ))
        
        return findings
    
    def perform_audit(self) -> List[SecurityFinding]:
        """Perform complete security audit"""
        logger.info("Starting SearXNG security audit")
        
        # Run all audit functions
        self.findings.extend(self.audit_network_exposure())
        self.findings.extend(self.audit_configuration_secrets())
        self.findings.extend(self.audit_query_minimization())
        self.findings.extend(self.audit_rate_limiting())
        self.findings.extend(self.audit_upstream_disclosure())
        self.findings.extend(self.audit_engine_security())
        self.findings.extend(self.audit_container_security())
        
        return self.findings
    
    def generate_report(self) -> str:
        """Generate security audit report"""
        report = []
        report.append("SearXNG Security Audit Report")
        report.append("=" * 50)
        report.append("")
        
        # Summary
        critical_count = sum(1 for f in self.findings if f.severity == 'critical')
        high_count = sum(1 for f in self.findings if f.severity == 'high')
        medium_count = sum(1 for f in self.findings if f.severity == 'medium')
        low_count = sum(1 for f in self.findings if f.severity == 'low')
        
        report.append("Summary:")
        report.append(f"  Critical: {critical_count}")
        report.append(f"  High: {high_count}")
        report.append(f"  Medium: {medium_count}")
        report.append(f"  Low: {low_count}")
        report.append(f"  Total: {len(self.findings)}")
        report.append("")
        
        # Findings by severity
        severity_order = ['critical', 'high', 'medium', 'low']
        for severity in severity_order:
            findings_by_severity = [f for f in self.findings if f.severity == severity]
            if findings_by_severity:
                report.append(f"{severity.upper()} SEVERITY FINDINGS:")
                report.append("-" * 30)
                
                for finding in findings_by_severity:
                    report.append(f"\n[{severity.upper()}] {finding.title}")
                    report.append(f"  Category: {finding.category}")
                    report.append(f"  Description: {finding.description}")
                    report.append(f"  Recommendation: {finding.recommendation}")
                    
                    if finding.affected_files:
                        report.append(f"  Affected Files:")
                        for file in finding.affected_files:
                            report.append(f"    - {file}")
                
                report.append("")
        
        # Overall security score
        total_score = 0
        max_score = len(self.findings) * 100
        
        for finding in self.findings:
            if finding.severity == 'critical':
                total_score += 0
            elif finding.severity == 'high':
                total_score += 20
            elif finding.severity == 'medium':
                total_score += 50
            elif finding.severity == 'low':
                total_score += 80
            else:
                total_score += 90
        
        security_percentage = (total_score / max_score * 100) if max_score > 0 else 100
        
        report.append("Security Score:")
        report.append(f"  {security_percentage:.1f}% ({total_score}/{max_score})")
        
        if security_percentage >= 90:
            report.append("  Status: EXCELLENT")
        elif security_percentage >= 70:
            report.append("  Status: GOOD")
        elif security_percentage >= 50:
            report.append("  Status: FAIR")
        else:
            report.append("  Status: POOR - immediate attention required")
        
        return "\n".join(report)


def main():
    """Main function"""
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    
    auditor = SearXNGSecurityAuditor(project_root)
    findings = auditor.perform_audit()
    
    # Generate and print report
    report = auditor.generate_report()
    print(report)
    
    # Return appropriate exit code
    critical_findings = [f for f in findings if f.severity == 'critical']
    if critical_findings:
        logger.error("Critical security issues found!")
        sys.exit(2)
    elif findings:
        logger.warning("Security issues found - review recommendations")
        sys.exit(1)
    else:
        logger.info("No security issues found")
        sys.exit(0)


if __name__ == "__main__":
    main()